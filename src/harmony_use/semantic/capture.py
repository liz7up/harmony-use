"""Opt-in local failure artifact capture with strict whitelisting and user-only permissions."""

from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from harmony_use.perception.a11y import QueryTree

from .results import FailureCapture, SemanticResult


def _write_exclusive(path: Path, data: bytes) -> None:
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        handle = os.fdopen(fd, "wb")
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise
    with handle:
        handle.write(data)


def capture_failure_artifacts(
    device,
    failure: FailureCapture,
    result: SemanticResult,
    last_tree: Optional[QueryTree],
    *,
    display_id: int = 0,
) -> Optional[dict[str, Any]]:
    """Persist whitelisted manifest and optional layout/screenshot on failure."""
    now = time.time()
    directory = Path(failure.directory)
    prefix = f"failure_{int(now)}_{uuid.uuid4().hex[:8]}"
    try:
        if directory.exists():
            if not directory.is_dir():
                return {"status": "directory_error", "error": "NotADirectoryError"}
            target_dir = directory / prefix
            os.mkdir(target_dir, 0o700)
            try:
                os.chmod(target_dir, 0o700)
            except OSError:
                pass
        else:
            target_dir = directory
            os.makedirs(target_dir, mode=0o700, exist_ok=True)
            try:
                os.chmod(target_dir, 0o700)
            except OSError:
                pass
    except OSError as exc:
        return {"status": "directory_error", "error": type(exc).__name__}

    manifest: dict[str, Any] = {
        "operation": result.operation,
        "reason": result.reason,
        "phase": result.phase,
        "dispatch": result.dispatch,
        "verified": result.verified,
        "requires_user_action": result.requires_user_action,
        "attempts": result.attempts,
        "elapsed_ms": result.elapsed_ms,
        "match_count": result.match_count,
        "locator_keys": list(result.locator_keys),
        "captured_at": now,
    }
    if target_dir != directory:
        manifest["capture_dir"] = target_dir.name

    if failure.save_layout:
        if last_tree is not None and last_tree.raw_payload is not None:
            layout_path = target_dir / f"{prefix}_layout.json"
            try:
                raw_bytes = json.dumps(
                    last_tree.raw_payload, ensure_ascii=False, indent=2
                ).encode("utf-8")
                _write_exclusive(layout_path, raw_bytes)
                manifest["layout_status"] = "saved"
                manifest["layout_captured_at"] = last_tree.captured_at
                manifest["layout_file"] = layout_path.name
            except OSError as exc:
                manifest["layout_status"] = f"write_failed:{type(exc).__name__}"
        else:
            manifest["layout_status"] = "missing"

    if failure.save_screenshot:
        shot_started = time.time()
        try:
            shot = device.screenshot(
                display_id=display_id,
                update_mapper=False,
                timeout=failure.timeout_s,
            )
            shot_done = time.time()
            ext = "jpeg" if "jpeg" in shot.media_type else "bin"
            shot_path = target_dir / f"{prefix}_screenshot.{ext}"
            _write_exclusive(shot_path, shot.data)
            manifest["screenshot_status"] = "saved"
            manifest["screenshot_captured_at"] = shot_done
            manifest["screenshot_lag_ms"] = max(0, int(round((shot_done - now) * 1000.0)))
            manifest["screenshot_file"] = shot_path.name
        except Exception as exc:
            manifest["screenshot_status"] = f"failed:{type(exc).__name__}"
            manifest["screenshot_lag_ms"] = max(
                0, int(round((time.time() - shot_started) * 1000.0))
            )

    manifest_path = target_dir / f"{prefix}_manifest.json"
    try:
        _write_exclusive(
            manifest_path,
            json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
        )
        manifest["manifest_file"] = manifest_path.name
        manifest["status"] = "saved"
    except OSError as exc:
        manifest["status"] = f"manifest_write_failed:{type(exc).__name__}"
    return manifest
