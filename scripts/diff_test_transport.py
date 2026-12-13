#!/usr/bin/env python3
"""Real-device differential, fallback, PID-invariance, and benchmark verifier for M3.

Runs identical operations through HdcCliTransport and HdcServerTransport,
asserts output/exit-code/hash parity, verifies auto-fallback on closed/stopped
server ports, checks that the local hdc server PID never changes, and measures
CLI vs Server latency.

Examples:
    PYTHONPATH=src python3 scripts/diff_test_transport.py
    PYTHONPATH=src python3 scripts/diff_test_transport.py --target 127.0.0.1:39609
    PYTHONPATH=src python3 scripts/diff_test_transport.py --target 192.0.2.42:5555 --json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from harmony_use.device import HarmonyDevice, connect  # noqa: E402
from harmony_use.errors import CommandExecutionError, TransportError  # noqa: E402
from harmony_use.transport import (  # noqa: E402
    HdcCliTransport,
    HdcServerTransport,
    shell_batch_readonly,
)
from harmony_use.perception.device_info import device_props_script  # noqa: E402


def parse_hdc_server_pids(proc_lines: Sequence[str]) -> list[int]:
    """Extract PIDs of running `hdc -m ...` server processes from `ps -eo pid,command`."""
    pids: list[int] = []
    for raw in proc_lines:
        line = raw.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) < 2 or not parts[0].isdigit():
            continue
        pid = int(parts[0])
        tokens = parts[1].split()
        if not tokens:
            continue
        exe = os.path.basename(tokens[0]).lower()
        if exe not in {"hdc", "hdc.exe"}:
            continue
        if "-m" not in tokens[1:]:
            continue
        if pid not in pids:
            pids.append(pid)
    return sorted(pids)


def find_hdc_server_pids() -> list[int]:
    """Return sorted PIDs of currently running local hdc server processes (POSIX)."""
    if os.name != "posix":
        return []
    proc = subprocess.run(
        ["ps", "-eo", "pid,command"],
        shell=False,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=3.0,
    )
    if proc.returncode != 0:
        return []
    return parse_hdc_server_pids((proc.stdout or "").splitlines())


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _unused_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _assert_eq(label: str, cli_val, srv_val, results: list[dict]) -> None:
    ok = cli_val == srv_val
    entry = {"check": label, "ok": ok}
    if not ok:
        entry["cli"] = repr(cli_val)[:200]
        entry["server"] = repr(srv_val)[:200]
    results.append(entry)


def run_differential(
    cli: HdcCliTransport,
    srv: HdcServerTransport,
    *,
    skip_selftest: bool = False,
) -> list[dict]:
    checks: list[dict] = []

    # 1. list_targets
    _assert_eq("list_targets", cli.list_targets(), srv.list_targets(), checks)

    # 2. shell success cases (ASCII, UTF-8, quotes, CRLF/CR, literal [Fail])
    shell_cases = [
        ("shell_true", ["true"]),
        ("shell_utf8_quotes", ["printf", '你好鸿蒙 🚀 "quoted"\nline2\n']),
        ("shell_crlf", ["printf", "alpha\r\nbeta\rgamma\r\n"]),
        ("shell_literal_fail_rc0", ["printf", "[Fail]benign output\n"]),
    ]
    for name, argv in shell_cases:
        r_cli = cli.shell(argv)
        r_srv = srv.shell(argv)
        _assert_eq(
            name,
            (r_cli.returncode, r_cli.stdout, "\r" in r_cli.stdout),
            (r_srv.returncode, r_srv.stdout, "\r" in r_srv.stdout),
            checks,
        )

    # 3. shell non-zero exit codes (42 and 127)
    err_cases = [
        ("shell_nonzero_42", ["sh", "-c", "printf 'partial\\n'; exit 42"], 42),
        ("shell_missing_cmd_127", ["__harmony_use_missing_cmd_999__"], 127),
    ]
    for name, argv, expected_rc in err_cases:
        r_cli = cli.shell(argv, check=False)
        r_srv = srv.shell(argv, check=False)
        _assert_eq(
            f"{name}_check_false",
            (r_cli.returncode, r_cli.stdout),
            (r_srv.returncode, r_srv.stdout),
            checks,
        )
        exc_cli = exc_srv = None
        try:
            cli.shell(argv, check=True)
        except CommandExecutionError as exc:
            exc_cli = (exc.returncode, exc.stdout)
        try:
            srv.shell(argv, check=True)
        except CommandExecutionError as exc:
            exc_srv = (exc.returncode, exc.stdout)
        _assert_eq(
            f"{name}_check_true",
            (exc_cli is not None and exc_cli[0] == expected_rc, exc_cli),
            (exc_srv is not None and exc_srv[0] == expected_rc, exc_srv),
            checks,
        )

    # 4. host_command
    h_cli = cli.host_command(["fport", "ls"])
    h_srv = srv.host_command(["fport", "ls"])
    _assert_eq(
        "host_command_fport_ls",
        (h_cli.returncode, h_cli.stdout),
        (h_srv.returncode, h_srv.stdout),
        checks,
    )

    # 5. send_file / recv_file (0B, 64KB binary, 410KB synthetic JPEG) + missing file
    tag = uuid.uuid4().hex[:8]
    remote_files: list[str] = []
    payloads = [
        ("empty.bin", b""),
        ("bin64k.bin", os.urandom(64 * 1024)),
        ("large410k.jpg", b"\xff\xd8\xff\xe0" + os.urandom(410 * 1024) + b"\xff\xd9"),
    ]
    try:
        with tempfile.TemporaryDirectory() as tmp:
            for fname, data in payloads:
                src = os.path.join(tmp, f"src_{fname}")
                with open(src, "wb") as fh:
                    fh.write(data)
                expected_hash = _sha256_bytes(data)
                r_cli_path = f"/data/local/tmp/hu_diff_{tag}_cli_{fname}"
                r_srv_path = f"/data/local/tmp/hu_diff_{tag}_srv_{fname}"
                remote_files.extend([r_cli_path, r_srv_path])

                cli.send_file(src, r_cli_path)
                srv.send_file(src, r_srv_path)
                out_cli = os.path.join(tmp, f"out_cli_{fname}")
                out_srv = os.path.join(tmp, f"out_srv_{fname}")
                cli.recv_file(r_cli_path, out_cli)
                srv.recv_file(r_srv_path, out_srv)
                _assert_eq(
                    f"file_roundtrip_{fname}",
                    (_sha256_file(out_cli) == expected_hash, _sha256_file(out_cli)),
                    (_sha256_file(out_srv) == expected_hash, _sha256_file(out_srv)),
                    checks,
                )

            missing_remote = f"/data/local/tmp/hu_diff_{tag}_missing.bin"
            cli_raised = srv_raised = False
            try:
                cli.recv_file(missing_remote, os.path.join(tmp, "m_cli.bin"))
            except CommandExecutionError:
                cli_raised = True
            try:
                srv.recv_file(missing_remote, os.path.join(tmp, "m_srv.bin"))
            except CommandExecutionError:
                srv_raised = True
            _assert_eq("file_recv_missing_raises", (True, cli_raised), (True, srv_raised), checks)
    finally:
        if remote_files:
            try:
                cli.shell(["rm", "-f", *remote_files], check=False)
            except Exception:
                pass

    # 6. shell_batch
    batch_cmds = [
        "printf '批量中文\\n'",
        "param get const.product.model",
        "sh -c 'printf err_line\\n; exit 7'",
        "printf 'a\\r\\nb\\n'",
    ]
    b_cli = cli.shell_batch(batch_cmds)
    b_srv = srv.shell_batch(batch_cmds)
    _assert_eq(
        "shell_batch",
        [(r.returncode, r.stdout) for r in b_cli],
        [(r.returncode, r.stdout) for r in b_srv],
        checks,
    )

    # 7. High-level selftest parity
    if not skip_selftest:
        st_cli = HarmonyDevice(cli).selftest()
        st_srv = HarmonyDevice(srv).selftest()
        _assert_eq(
            "selftest_parity",
            (
                st_cli["ok"],
                st_cli["target"],
                st_cli["device_type"],
                [(c["name"], c["ok"]) for c in st_cli["checks"]],
            ),
            (
                st_srv["ok"],
                st_srv["target"],
                st_srv["device_type"],
                [(c["name"], c["ok"]) for c in st_srv["checks"]],
            ),
            checks,
        )
        checks.append(
            {
                "check": "selftest_transport_labels",
                "ok": st_cli.get("transport") == "cli" and st_srv.get("transport") == "server",
                "cli_elapsed_ms": st_cli.get("elapsed_ms"),
                "server_elapsed_ms": st_srv.get("elapsed_ms"),
            }
        )

    return checks


def run_fallback_checks(
    *, target: Optional[str], hdc_path: Optional[str], test_stop_server: bool
) -> list[dict]:
    checks: list[dict] = []
    closed_port = _unused_port()

    # 1. Closed port: auto falls back to CLI with fallback_reason in selftest
    pids_before = find_hdc_server_pids()
    dev_fb = connect(
        target=target, hdc_path=hdc_path, transport="auto", server_port=closed_port
    )
    st_fb = dev_fb.selftest()
    checks.append(
        {
            "check": "fallback_closed_port_auto",
            "ok": (
                isinstance(dev_fb.transport, HdcCliTransport)
                and st_fb.get("transport") == "cli"
                and bool(st_fb.get("fallback_reason"))
                and str(closed_port) in st_fb.get("fallback_reason", "")
            ),
            "fallback_reason": st_fb.get("fallback_reason"),
        }
    )

    # 2. Closed port: strict server mode raises TransportError and never spawns server
    raised_strict = False
    try:
        connect(
            target=target,
            hdc_path=hdc_path,
            transport="server",
            server_port=closed_port,
        )
    except TransportError:
        raised_strict = True
    pids_after = find_hdc_server_pids()
    checks.append(
        {
            "check": "fallback_closed_port_strict_server",
            "ok": raised_strict and pids_before == pids_after,
            "pids_before": pids_before,
            "pids_after": pids_after,
        }
    )

    # 3. Optional stopped-server test (explicit opt-in only)
    if test_stop_server:
        cli_helper = HdcCliTransport(target=target, hdc_path=hdc_path)
        cli_helper.host_command(["kill"], check=False, use_target=False)
        time.sleep(0.5)
        pids_dead = find_hdc_server_pids()
        strict_dead_raised = False
        try:
            connect(target=target, hdc_path=hdc_path, transport="server")
        except TransportError:
            strict_dead_raised = True
        pids_still_dead = find_hdc_server_pids()
        checks.append(
            {
                "check": "stopped_server_never_spawned_by_server_transport",
                "ok": (not pids_dead) and strict_dead_raised and (not pids_still_dead),
                "pids_after_kill": pids_dead,
                "pids_after_server_probe": pids_still_dead,
            }
        )
        dev_auto = connect(target=target, hdc_path=hdc_path, transport="auto")
        st_auto = dev_auto.selftest()
        checks.append(
            {
                "check": "stopped_server_auto_fallback",
                "ok": (
                    isinstance(dev_auto.transport, HdcCliTransport)
                    and st_auto.get("transport") == "cli"
                    and bool(st_auto.get("fallback_reason"))
                ),
                "fallback_reason": st_auto.get("fallback_reason"),
            }
        )

    return checks


def run_benchmarks(
    cli: HdcCliTransport, srv: HdcServerTransport, runs: int
) -> dict:
    if runs <= 0:
        return {}

    def measure(fn, count: int) -> dict:
        samples = []
        for _ in range(count):
            t0 = time.perf_counter()
            fn()
            samples.append((time.perf_counter() - t0) * 1000.0)
        return {
            "runs": count,
            "min_ms": round(min(samples), 2),
            "median_ms": round(statistics.median(samples), 2),
            "max_ms": round(max(samples), 2),
        }

    shell_cli = measure(lambda: cli.shell(["true"]), runs)
    shell_srv = measure(lambda: srv.shell(["true"]), runs)
    shell_delta_pct = round(
        (shell_srv["median_ms"] - shell_cli["median_ms"]) / shell_cli["median_ms"] * 100.0,
        1,
    )

    obs_cmds = [
        device_props_script(),
        "hidumper -s DisplayManagerService -a -a",
        "hidumper -s WindowManagerService -a -a",
        "bm dump -a",
        "hidumper -s MultimodalInput -a -c",
        "hidumper -s MultimodalInput -a -L",
    ]
    obs_runs = max(1, min(3, runs))

    def unbatched_cli_obs():
        for cmd in obs_cmds:
            cli.shell_raw(cmd, check=False)

    def batched_srv_obs():
        shell_batch_readonly(srv, obs_cmds)

    obs_cli = measure(unbatched_cli_obs, obs_runs)
    obs_srv = measure(batched_srv_obs, obs_runs)
    obs_delta_pct = round(
        (obs_srv["median_ms"] - obs_cli["median_ms"]) / obs_cli["median_ms"] * 100.0,
        1,
    )

    return {
        "shell_true": {
            "cli": shell_cli,
            "server": shell_srv,
            "median_delta_pct": shell_delta_pct,
        },
        "readonly_observation_6cmd": {
            "cli_unbatched": obs_cli,
            "server_batched": obs_srv,
            "median_delta_pct": obs_delta_pct,
        },
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Real-device differential, fallback, and benchmark verifier for HdcServerTransport"
    )
    parser.add_argument("--target", help="Explicit hdc target (e.g. 127.0.0.1:39609)")
    parser.add_argument("--hdc", help="Explicit hdc binary path")
    parser.add_argument("--server-port", type=int, help="Explicit hdc server port")
    parser.add_argument(
        "--bench-runs", type=int, default=10, help="Number of shell true iterations (0 to skip)"
    )
    parser.add_argument("--skip-selftest", action="store_true")
    parser.add_argument(
        "--test-stop-server",
        action="store_true",
        help="Also kill the local hdc server to verify stopped-server fallback (disrupts active sessions)",
    )
    parser.add_argument("--json", action="store_true", help="Print JSON report")
    args = parser.parse_args(argv)

    pids_before = find_hdc_server_pids()
    if os.name == "posix" and not pids_before and not args.test_stop_server:
        sys.stderr.write(
            "ERROR: no running `hdc -m` server detected. Start it first (e.g. `hdc list targets`) "
            "so PID invariance can be verified.\n"
        )
        return 2

    cli = HdcCliTransport(target=args.target, hdc_path=args.hdc)
    srv = HdcServerTransport(target=cli.target, port=args.server_port)

    diff_checks = run_differential(cli, srv, skip_selftest=args.skip_selftest)
    pids_after_diff = find_hdc_server_pids()
    pid_invariant = (os.name != "posix") or (pids_before == pids_after_diff)
    diff_checks.append(
        {
            "check": "hdc_server_pid_unchanged",
            "ok": pid_invariant,
            "pids_before": pids_before,
            "pids_after": pids_after_diff,
        }
    )

    benchmarks = run_benchmarks(cli, srv, args.bench_runs)
    pids_after_bench = find_hdc_server_pids()
    if os.name == "posix":
        diff_checks.append(
            {
                "check": "hdc_server_pid_unchanged_after_bench",
                "ok": pids_before == pids_after_bench,
                "pids_before": pids_before,
                "pids_after": pids_after_bench,
            }
        )

    fallback_checks = run_fallback_checks(
        target=cli.target,
        hdc_path=args.hdc,
        test_stop_server=args.test_stop_server,
    )

    all_checks = diff_checks + fallback_checks
    overall_ok = all(item.get("ok") for item in all_checks)
    report = {
        "ok": overall_ok,
        "target": cli.target,
        "server_endpoint": f"{srv.host}:{srv.port}",
        "pids_before": pids_before,
        "differential_checks": diff_checks,
        "fallback_checks": fallback_checks,
        "benchmarks": benchmarks,
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"Target: {cli.target} | Server: {srv.host}:{srv.port} | PIDs before: {pids_before}")
        for item in all_checks:
            mark = "PASS" if item["ok"] else "FAIL"
            extra = {k: v for k, v in item.items() if k not in {"check", "ok"}}
            suffix = f"  {extra}" if extra else ""
            print(f"  [{mark}] {item['check']}{suffix}")
        if benchmarks:
            st = benchmarks["shell_true"]
            ob = benchmarks["readonly_observation_6cmd"]
            print("Benchmarks:")
            print(
                f"  shell true ({st['cli']['runs']}x): "
                f"CLI median={st['cli']['median_ms']}ms vs Server median={st['server']['median_ms']}ms "
                f"({st['median_delta_pct']:+.1f}%)"
            )
            print(
                f"  6-cmd readonly obs: "
                f"CLI unbatched={ob['cli_unbatched']['median_ms']}ms vs Server batched={ob['server_batched']['median_ms']}ms "
                f"({ob['median_delta_pct']:+.1f}%)"
            )
        print("OVERALL:", "PASS" if overall_ok else "FAIL")
    return 0 if overall_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
