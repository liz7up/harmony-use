"""Lightweight zero-dependency transport timing trace (HARMONY_TRACE=1)."""

from __future__ import annotations

import os
import sys

_TRUTHY = {"1", "true", "yes", "on"}


def trace_enabled() -> bool:
    """Return True when transport tracing is enabled via environment."""
    flag = os.environ.get("HARMONY_TRACE", "").strip().lower()
    if flag in _TRUTHY:
        return True
    return bool(os.environ.get("HARMONY_TRACE_FILE", "").strip())


def emit_trace(
    transport_kind: str,
    op: str,
    elapsed_ms: float,
    *,
    target: str = "",
    cmd: str = "",
    rc: int | None = None,
    error: str = "",
    extra: dict | None = None,
) -> None:
    """Write a single-line trace record to HARMONY_TRACE_FILE or stderr (never stdout)."""
    if not trace_enabled():
        return
    parts = [
        "[harmony-use trace]",
        f"transport={transport_kind}",
        f"op={op}",
    ]
    # Keep arbitrary command arguments, device identifiers and exception text
    # out of both sinks. The same rule applies to CLI and socket transports.
    if rc is not None:
        parts.append(f"rc={rc}")
    parts.append(f"elapsed_ms={elapsed_ms:.1f}")
    if error:
        parts.append("error=1")
    if extra and extra.get("reconnected") == "1":
        parts.append("reconnected=1")
    line = " ".join(parts) + "\n"
    trace_file = os.environ.get("HARMONY_TRACE_FILE", "").strip()
    try:
        if trace_file:
            with open(trace_file, "a", encoding="utf-8") as handle:
                handle.write(line)
        else:
            sys.stderr.write(line)
            sys.stderr.flush()
    except OSError:
        pass
