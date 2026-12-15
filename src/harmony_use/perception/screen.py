"""Screenshot capture and scaling helpers."""

from __future__ import annotations

import os
import tempfile
import uuid

from harmony_use.errors import CommandExecutionError
from harmony_use.models import CoordinateMapper, Screenshot
from harmony_use.transport.base import shell_readonly


def compute_scaled_size(phys_w, phys_h, max_width=None, max_height=None):
    """Compute aspect-preserving dimensions, never upscaling."""
    if max_width is None and max_height is None:
        return phys_w, phys_h
    scale = 1.0
    if max_width is not None:
        scale = min(scale, max_width / phys_w)
    if max_height is not None:
        scale = min(scale, max_height / phys_h)
    return max(1, int(phys_w * scale)), max(1, int(phys_h * scale))


def capture_screenshot(
    transport,
    display_id=0,
    physical_size=None,
    max_width=1280,
    max_height=None,
    fmt="jpeg",
    save_path=None,
    timeout=30.0,
):
    """Capture a screenshot to bytes, always removing temporary files."""
    if physical_size:
        phys_w, phys_h = physical_size
    else:
        phys_w = phys_h = 0
    width = height = None
    if phys_w and phys_h:
        width, height = compute_scaled_size(phys_w, phys_h, max_width, max_height)
    ext = "jpeg" if fmt == "jpeg" else fmt
    remote = f"/data/local/tmp/hu_shot_{uuid.uuid4().hex}.{ext}"
    local = None
    try:
        argv = ["snapshot_display", "-i", str(display_id)]
        if width and height and (width != phys_w or height != phys_h):
            argv += ["-w", str(width), "-h", str(height)]
        argv += ["-f", remote]
        shell_readonly(transport, argv, timeout=timeout)
        fd, local = tempfile.mkstemp(prefix="hu_shot_", suffix="." + ext)
        os.close(fd)
        transport.recv_file(remote, local, timeout=timeout)
        with open(local, "rb") as file:
            data = file.read()
        if not data:
            raise CommandExecutionError(
                "screenshot remote file missing or empty", " ".join(argv), 1
            )
        if width is None:
            width = phys_w or max_width or 0
        if height is None:
            height = phys_h or width
        media_type = "image/jpeg" if ext in {"jpeg", "jpg"} else f"image/{ext}"
        shot = Screenshot(
            data=data,
            media_type=media_type,
            width=width,
            height=height,
            physical_width=phys_w or width,
            physical_height=phys_h or height,
            display_id=display_id,
            mapper=CoordinateMapper(phys_w or width, phys_h or height, width, height),
        )
        if save_path:
            shot.save(save_path)
        return shot
    finally:
        try:
            transport.shell(["rm", "-f", remote], timeout=1.0, check=False)
        except Exception:
            pass
        if local:
            try:
                os.unlink(local)
            except OSError:
                pass
