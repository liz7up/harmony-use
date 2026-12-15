"""HDC command-line transport."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import time
from pathlib import Path
from typing import Optional, Sequence

from harmony_use.errors import (
    CommandExecutionError,
    DeviceNotFoundError,
    ValidationError,
)

from .base import (
    CommandResult,
    has_hdc_fail,
    is_disconnect_failure,
    is_global_host_command,
    parse_shell_result,
    resolve_target_from_list,
    validate_remote_path,
    build_batch_script,
    parse_batch_result,
    validate_target,
    wrap_shell_cmd_with_sentinel,
)
from .trace import emit_trace


def _decode_timeout_stream(stream) -> str:
    if stream is None:
        return ""
    if isinstance(stream, bytes):
        return stream.decode("utf-8", errors="replace")
    return str(stream)


def _binary_variants(path: Path) -> list[Path]:
    if path.is_dir():
        variants = [path / "hdc"]
        if os.name == "nt":
            variants.insert(0, path / "hdc.exe")
        else:
            variants.append(path / "hdc.exe")
        return variants
    return [path]


def discover_hdc(explicit=None):
    """Discover the platform hdc executable without assuming a fixed install path."""
    candidates = []
    for value in (
        explicit,
        os.environ.get("HARMONY_HDC_PATH"),
        os.environ.get("HDC_PATH"),
    ):
        if value:
            candidates.extend(_binary_variants(Path(value)))

    hdc_home = os.environ.get("HDC_HOME")
    if hdc_home:
        home = Path(hdc_home)
        candidates.extend(
            [home / "toolchains" / "hdc", home / "hdc", home / "bin" / "hdc"]
        )

    found = shutil.which("hdc")
    if found:
        candidates.append(Path(found))

    for variable in ("DEVECO_SDK_HOME", "DEVECO_STUDIO_HOME"):
        root_value = os.environ.get(variable)
        if not root_value:
            continue
        root = Path(root_value)
        candidates.extend(
            [
                root / "sdk" / "default" / "openharmony" / "toolchains" / "hdc",
                root / "default" / "openharmony" / "toolchains" / "hdc",
                root / "openharmony" / "toolchains" / "hdc",
                root
                / "Contents"
                / "sdk"
                / "default"
                / "openharmony"
                / "toolchains"
                / "hdc",
                root / "toolchains" / "hdc",
                root / "bin" / "hdc",
            ]
        )

    home = Path.home()
    candidates.extend(
        [
            home / "Documents" / "deveco_tools" / "pin-bin" / "hdc",
            home
            / "command-line-tools"
            / "sdk"
            / "default"
            / "openharmony"
            / "toolchains"
            / "hdc",
        ]
    )
    if os.name == "nt":
        candidates.extend(
            candidate.with_name("hdc.exe") for candidate in list(candidates)
        )

    for candidate in candidates:
        if candidate.exists() and os.access(candidate, os.X_OK):
            return str(candidate)
    if explicit:
        raise DeviceNotFoundError(f"hdc binary not found or not executable: {explicit}")
    raise DeviceNotFoundError(
        "hdc binary not found; install OpenHarmony command-line tools or set HARMONY_HDC_PATH"
    )


def list_hdc_targets(hdc_path=None):
    """List HDC targets without requiring target selection."""
    hdc = discover_hdc(hdc_path)
    started = time.perf_counter()
    try:
        process = subprocess.run(
            [hdc, "list", "targets"],
            shell=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
    except subprocess.TimeoutExpired as exc:
        emit_trace(
            "cli",
            "list_targets",
            (time.perf_counter() - started) * 1000.0,
            cmd="list targets",
            error="timed out after 10s",
        )
        raise CommandExecutionError(
            "hdc list targets timed out after 10s",
            "hdc list targets",
            None,
            _decode_timeout_stream(exc.stdout),
            _decode_timeout_stream(exc.stderr),
        ) from exc
    raw_res = CommandResult(process.returncode, process.stdout or "", process.stderr or "")
    failed = raw_res.returncode != 0 or has_hdc_fail(raw_res)
    emit_trace(
        "cli",
        "list_targets",
        (time.perf_counter() - started) * 1000.0,
        rc=(raw_res.returncode or 1) if failed else 0,
        cmd="list targets",
    )
    if failed:
        raise CommandExecutionError(
            "hdc list targets failed",
            "hdc list targets",
            raw_res.returncode or 1,
            raw_res.stdout,
            raw_res.stderr,
        )
    return [
        line.strip()
        for line in (process.stdout or "").splitlines()
        if line.strip() and line.strip().lower() != "[empty]"
    ]


def run_hdc_global_command(
    argv: Sequence[str],
    hdc_path=None,
    timeout: float = 30.0,
    check: bool = True,
) -> CommandResult:
    """Run a targetless global HDC host command without resolving a target."""
    parts = [str(part) for part in argv]
    if not parts:
        raise ValidationError("host_command argv must not be empty")
    hdc = discover_hdc(hdc_path)
    cmd_str = " ".join(parts)
    started = time.perf_counter()
    try:
        process = subprocess.run(
            [hdc, *parts],
            shell=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        emit_trace(
            "cli",
            "host_command",
            (time.perf_counter() - started) * 1000.0,
            cmd=cmd_str,
            error=f"timed out after {timeout}s",
        )
        raise CommandExecutionError(
            f"hdc command timed out after {timeout}s",
            cmd_str,
            None,
            _decode_timeout_stream(exc.stdout),
            _decode_timeout_stream(exc.stderr),
        ) from exc
    result = CommandResult(process.returncode, process.stdout or "", process.stderr or "")
    failed = result.returncode != 0 or has_hdc_fail(result)
    if failed and result.returncode == 0:
        result = CommandResult(1, result.stdout, result.stderr)
    emit_trace(
        "cli",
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


class HdcCliTransport:
    """Transport implementation using the hdc command-line executable."""

    transport_kind = "cli"

    def __init__(self, target=None, hdc_path=None):
        self.hdc_path = discover_hdc(hdc_path)
        self.fallback_reason: Optional[str] = None
        self.requested_transport: str = "cli"
        self.target = validate_target(self._resolve_target(target))

    def _run_local(self, argv, timeout=30.0):
        if timeout is not None and timeout < 0.001:
            cmd_str = " ".join(str(part) for part in argv[1:])
            raise CommandExecutionError(
                "hdc command timed out before dispatch",
                cmd_str,
                None,
                timed_out=True,
            )
        try:
            process = subprocess.run(
                argv,
                shell=False,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            cmd_str = " ".join(str(part) for part in argv[1:])
            err = CommandExecutionError(
                f"hdc command timed out after {timeout}s",
                cmd_str,
                None,
                _decode_timeout_stream(exc.stdout),
                _decode_timeout_stream(exc.stderr),
                timed_out=True,
            )
            if err.sensitive:
                raise err from None
            raise err from exc
        return CommandResult(
            process.returncode, process.stdout or "", process.stderr or ""
        )

    def list_targets(self):
        started = time.perf_counter()
        try:
            result = self._run_local([self.hdc_path, "list", "targets"], timeout=10)
        except Exception as exc:
            emit_trace(
                self.transport_kind,
                "list_targets",
                (time.perf_counter() - started) * 1000.0,
                cmd="list targets",
                error=str(exc),
            )
            raise
        failed = result.returncode != 0 or has_hdc_fail(result)
        emit_trace(
            self.transport_kind,
            "list_targets",
            (time.perf_counter() - started) * 1000.0,
            rc=(result.returncode or 1) if failed else 0,
            cmd="list targets",
        )
        if failed:
            raise CommandExecutionError(
                "hdc list targets failed",
                "hdc list targets",
                result.returncode or 1,
                result.stdout,
                result.stderr,
            )
        return [
            line.strip()
            for line in result.stdout.splitlines()
            if line.strip() and line.strip().lower() != "[empty]"
        ]

    def _resolve_target(self, target):
        chosen = target or os.environ.get("HARMONY_TARGET")
        if chosen:
            return chosen
        return resolve_target_from_list(self.list_targets())

    def _invoke_shell(self, remote_cmd, timeout):
        wrapped = wrap_shell_cmd_with_sentinel(remote_cmd)
        raw = self._run_local(
            [self.hdc_path, "-t", self.target, "shell", wrapped], timeout
        )
        return parse_shell_result(raw)

    def _reconnect_once(self, timeout=15.0):
        if ":" in self.target and timeout >= 0.001:
            try:
                self._run_local([self.hdc_path, "tconn", self.target], timeout=min(15.0, timeout))
            except CommandExecutionError:
                pass

    def shell(
        self,
        argv: Sequence[str],
        timeout: float = 30.0,
        check: bool = True,
        retry_on_disconnect: bool = False,
    ):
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
    ):
        started = time.perf_counter()
        deadline = time.monotonic() + float(timeout)
        reconnected = False
        try:
            rem = deadline - time.monotonic()
            if rem < 0.001:
                raise CommandExecutionError(
                    f"hdc command timed out after {timeout}s", cmd, None, timed_out=True
                )
            result = self._invoke_shell(cmd, rem)
            if (
                retry_on_disconnect
                and is_disconnect_failure(result)
                and ":" in self.target
            ):
                rem = deadline - time.monotonic()
                if rem >= 0.001:
                    self._reconnect_once(timeout=rem)
                    reconnected = True
                    rem = deadline - time.monotonic()
                    if rem < 0.001:
                        raise CommandExecutionError(
                            f"hdc command timed out after {timeout}s",
                            cmd,
                            None,
                            timed_out=True,
                        )
                    result = self._invoke_shell(cmd, rem)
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
        local_argv = (
            [self.hdc_path, "-t", self.target, *parts]
            if targeted
            else [self.hdc_path, *parts]
        )
        cmd_str = " ".join(parts)
        started = time.perf_counter()
        deadline = time.monotonic() + float(timeout)
        reconnected = False
        try:
            rem = deadline - time.monotonic()
            if rem < 0.001:
                raise CommandExecutionError(f"hdc command timed out after {timeout}s", cmd_str, None)
            result = self._run_local(local_argv, rem)
            if (
                retry_on_disconnect
                and targeted
                and is_disconnect_failure(result)
                and ":" in self.target
            ):
                rem = deadline - time.monotonic()
                if rem >= 0.001:
                    self._reconnect_once(timeout=rem)
                    reconnected = True
                    rem = deadline - time.monotonic()
                    if rem < 0.001:
                        raise CommandExecutionError(
                            f"hdc command timed out after {timeout}s", cmd_str, None
                        )
                    result = self._run_local(local_argv, rem)
        except Exception as exc:
            emit_trace(
                self.transport_kind,
                "host_command",
                (time.perf_counter() - started) * 1000.0,
                target=self.target if targeted else "",
                cmd=cmd_str,
                error=str(exc),
            )
            raise
        failed = result.returncode != 0 or has_hdc_fail(result)
        if failed and result.returncode == 0:
            result = CommandResult(1, result.stdout, result.stderr)
        emit_trace(
            self.transport_kind,
            "host_command",
            (time.perf_counter() - started) * 1000.0,
            target=self.target if targeted else "",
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

    def _file_transfer(self, direction, first, second, timeout, retry_on_disconnect):
        if direction == "recv":
            validate_remote_path(first)
        else:
            validate_remote_path(second)
        argv = [self.hdc_path, "-t", self.target, "file", direction, first, second]
        started = time.perf_counter()
        deadline = time.monotonic() + float(timeout)
        reconnected = False
        try:
            rem = deadline - time.monotonic()
            if rem < 0.001:
                raise CommandExecutionError(
                    f"hdc file {direction} timed out after {timeout}s",
                    " ".join(argv[4:]),
                    None,
                    timed_out=True,
                )
            result = self._run_local(argv, rem)
            if (
                retry_on_disconnect
                and is_disconnect_failure(result)
                and ":" in self.target
            ):
                rem = deadline - time.monotonic()
                if rem >= 0.001:
                    self._reconnect_once(timeout=rem)
                    reconnected = True
                    rem = deadline - time.monotonic()
                    if rem < 0.001:
                        raise CommandExecutionError(
                            f"hdc file {direction} timed out after {timeout}s",
                            " ".join(argv[4:]),
                            None,
                            timed_out=True,
                        )
                    result = self._run_local(argv, rem)
        except Exception as exc:
            emit_trace(
                self.transport_kind,
                f"file_{direction}",
                (time.perf_counter() - started) * 1000.0,
                target=self.target,
                cmd=f"{first} -> {second}",
                error=str(exc),
            )
            raise
        failed = result.returncode != 0 or has_hdc_fail(result)
        emit_trace(
            self.transport_kind,
            f"file_{direction}",
            (time.perf_counter() - started) * 1000.0,
            target=self.target,
            rc=(result.returncode or 1) if failed else 0,
            cmd=f"{first} -> {second}",
            extra={"reconnected": "1"} if reconnected else None,
        )
        if failed:
            raise CommandExecutionError(
                f"hdc file {direction} failed",
                " ".join(argv[4:]),
                result.returncode or 1,
                result.stdout,
                result.stderr,
            )

    def recv_file(
        self,
        remote_path: str,
        local_path: str,
        timeout: float = 30.0,
        retry_on_disconnect: bool = True,
    ):
        self._file_transfer("recv", remote_path, local_path, timeout, retry_on_disconnect)

    def send_file(
        self,
        local_path: str,
        remote_path: str,
        timeout: float = 30.0,
        retry_on_disconnect: bool = False,
    ):
        self._file_transfer("send", local_path, remote_path, timeout, retry_on_disconnect)
