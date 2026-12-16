"""One-shot client setup helpers (e.g., WorkBuddy sandbox skill + MCP)."""

from __future__ import annotations

import json
import os
import shlex
import sys
import tempfile
from pathlib import Path
from typing import Optional

from harmony_use.bridge import _validate_port, bridge_status
from harmony_use.errors import ValidationError

WORKBUDDY_SKILL_MD = """---
name: harmony-use
description: Control and inspect HarmonyOS PC, tablet, or phone from WorkBuddy using harmony-use (--transport server / auto) over the local HDC TCP bridge, pairing with devecocli for offline build/check/signature.
---

# harmony-use (WorkBuddy Sandbox Guide)

WorkBuddy runs in an isolated user domain (`uid=20020202`), where `hdc` CLI and `devecocli device|run|log|ui` fail with UDS `bind uds addr fail! ret:-13`.

Pair the two tools cleanly:
- **`devecocli`** for offline build: `build`, `check`, `signature`, `docs`
- **`harmony-use --transport server`** (or default `auto`) for all real-device operations: `connect`, `install`, `launch`, `hilog`, `observe`, `click`, `fill`, `scroll-into-view`, `screenshot`

## Quick check

```sh
{doctor_cmd}
{devices_cmd}
```

If `doctor` reports `HDC server unreachable`, ask the user to run `{bridge_cmd}` once in HiShell (`uid=20020101`), then connect targets with:
`{connect_cmd}`

## Common commands

Use `bash -lc` in WorkBuddy when inherited environment variables are required.
- Observe UI + screenshot: `{cli_prefix} --target <TARGET> observe --include-screenshot --out /tmp/obs.jpg --json`
- UI tree: `{cli_prefix} --target <TARGET> ui-tree --window <WINDOW> --max-elements 100`
- Semantic click / fill: `{cli_prefix} --target <TARGET> click-element --locator '{{"text":"OK","exact":true}}' --json`
- Install & launch HAP: `{admin_cli_prefix} --target <TARGET> install app.hap --json`
- Focus occluded window: `{cli_prefix} --target <TARGET> focus <window> --activate --json`
- In WorkBuddy shell, use `/bin/rm -f` instead of `rm` (the `rm` shim fails with `/bin/bash: bad interpreter`).
"""


def _default_python_executable(explicit: Optional[str] = None) -> str:
    if explicit:
        return explicit
    hnp_py = "/data/service/hnp/bin/python3"
    current = sys.executable or ""
    if os.path.exists(current) and os.access(current, os.X_OK):
        if os.path.abspath(current).startswith("/data/service/hnp/"):
            if os.path.exists(hnp_py) and os.access(hnp_py, os.X_OK):
                return hnp_py
        return current
    if os.path.exists(hnp_py) and os.access(hnp_py, os.X_OK):
        return hnp_py
    return current


def _detect_source_pythonpath(explicit: Optional[str] = None) -> Optional[str]:
    if explicit is not None:
        return explicit or None
    pkg_dir = Path(__file__).resolve().parent
    parent = pkg_dir.parent
    if parent.name == "src" and (parent.parent / "pyproject.toml").is_file():
        return str(parent)
    return None


def build_workbuddy_mcp_entry(
    *,
    transport: str = "server",
    profile: str = "compact",
    allow_device_admin: bool = False,
    hitl_guard: bool = False,
    server_port: Optional[int] = None,
    hdc_path: Optional[str] = None,
    python_executable: Optional[str] = None,
    pythonpath: Optional[str] = None,
) -> dict:
    if transport not in {"server", "auto", "cli"}:
        raise ValidationError(f"transport must be server, auto, or cli (got {transport!r})")
    if profile not in {"compact", "full"}:
        raise ValidationError(f"profile must be compact or full (got {profile!r})")
    _validate_port(server_port, name="server_port")

    args = ["-m", "harmony_use.mcp.server", "--transport", transport]
    if profile == "compact":
        args.extend(["--profile", "compact"])
    if server_port is not None:
        args.extend(["--server-port", str(server_port)])
    if hdc_path:
        args.extend(["--hdc", str(hdc_path)])
    if allow_device_admin:
        args.append("--allow-device-admin")
    if hitl_guard:
        args.append("--hitl-guard")

    env: dict[str, str] = {}
    detected_pp = _detect_source_pythonpath(pythonpath)
    if detected_pp:
        env["PYTHONPATH"] = detected_pp

    return {
        "command": _default_python_executable(python_executable),
        "args": args,
        "env": env,
    }


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    existing_mode = None
    try:
        existing_mode = path.stat().st_mode & 0o777
    except OSError:
        pass
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        if existing_mode is not None:
            os.chmod(tmp_name, existing_mode)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _cli_commands(
    python_executable: str,
    pythonpath: Optional[str],
    *,
    transport: str,
    server_port: Optional[int],
    hdc_path: Optional[str],
) -> dict:
    prefix = [shlex.quote(python_executable), "-m", "harmony_use.cli"]
    if transport:
        prefix.extend(["--transport", transport])
    if server_port is not None:
        prefix.extend(["--server-port", str(server_port)])
    if hdc_path:
        prefix.extend(["--hdc", shlex.quote(str(hdc_path))])
    joined = " ".join(prefix)
    env_prefix = f"PYTHONPATH={shlex.quote(pythonpath)} " if pythonpath else ""
    bridge_cmd = (
        f"harmony-use bridge --port {server_port}"
        if server_port is not None
        else "harmony-use bridge"
    )
    return {
        "bridge_cmd": bridge_cmd,
        "doctor_cmd": f"{env_prefix}{joined} doctor --json",
        "devices_cmd": f"{env_prefix}{joined} devices",
        "cli_prefix": f"{env_prefix}{joined}",
        "admin_cli_prefix": f"{env_prefix}{joined} --allow-device-admin",
        "connect_cmd": f"{env_prefix}{joined} --allow-device-admin connect <ip:port>",
    }


def init_workbuddy(
    *,
    workbuddy_dir: Optional[str] = None,
    mode: str = "both",
    transport: str = "server",
    profile: str = "compact",
    allow_device_admin: bool = False,
    hitl_guard: bool = False,
    dry_run: bool = False,
    python_executable: Optional[str] = None,
    pythonpath: Optional[str] = None,
    server_port: Optional[int] = None,
    hdc_path: Optional[str] = None,
) -> dict:
    if mode not in {"both", "skill", "mcp"}:
        raise ValidationError(f"mode must be both, skill, or mcp (got {mode!r})")
    py_exe = _default_python_executable(python_executable)
    source_pp = _detect_source_pythonpath(pythonpath)
    entry = build_workbuddy_mcp_entry(
        transport=transport,
        profile=profile,
        allow_device_admin=allow_device_admin,
        hitl_guard=hitl_guard,
        server_port=server_port,
        hdc_path=hdc_path,
        python_executable=py_exe,
        pythonpath=pythonpath,
    )

    root = Path(workbuddy_dir) if workbuddy_dir else (Path.home() / ".workbuddy")
    skill_path = root / "skills" / "harmony-use" / "SKILL.md"
    mcp_path = root / "mcp.json"

    merge_data = None
    existing_servers: list[str] = []
    if mode in {"both", "mcp"}:
        data: dict = {}
        if mcp_path.exists():
            try:
                raw = mcp_path.read_text(encoding="utf-8")
                data = json.loads(raw) if raw.strip() else {}
            except (OSError, json.JSONDecodeError) as exc:
                raise ValidationError(f"invalid WorkBuddy mcp.json at {mcp_path}: {exc}") from exc
            if not isinstance(data, dict):
                raise ValidationError(f"WorkBuddy mcp.json at {mcp_path} must be a JSON object")
        servers = data.get("mcpServers")
        if servers is None:
            servers = {}
            data["mcpServers"] = servers
        elif not isinstance(servers, dict):
            raise ValidationError(f"WorkBuddy mcp.json 'mcpServers' at {mcp_path} must be an object")
        existing_servers = sorted(servers.keys())
        servers["harmony-use"] = entry
        merge_data = data

    cli_fields = _cli_commands(
        py_exe,
        source_pp,
        transport=transport,
        server_port=server_port,
        hdc_path=hdc_path,
    )

    written = []
    if mode in {"both", "skill"}:
        skill_content = WORKBUDDY_SKILL_MD.format(**cli_fields)
        if not dry_run:
            _atomic_write_text(skill_path, skill_content)
        written.append(str(skill_path))

    if merge_data is not None:
        if not dry_run:
            _atomic_write_text(
                mcp_path,
                json.dumps(merge_data, ensure_ascii=False, indent=2) + "\n",
            )
        written.append(str(mcp_path))

    bridge = bridge_status(port=server_port)
    next_steps = []
    if not bridge["running"]:
        next_steps.append(
            f"Run '{cli_fields['bridge_cmd']}' in HiShell (user domain) to start the TCP HDC server."
        )
    elif not bridge["targets"]:
        next_steps.append(f"Run '{cli_fields['connect_cmd']}'.")
    if mode in {"both", "mcp"}:
        next_steps.append("Start a new WorkBuddy session or restart WorkBuddy to load mcp.json.")

    return {
        "ok": True,
        "client": "workbuddy",
        "mode": mode,
        "dry_run": dry_run,
        "workbuddy_dir": str(root),
        "skill_path": str(skill_path) if mode in {"both", "skill"} else None,
        "mcp_path": str(mcp_path) if mode in {"both", "mcp"} else None,
        "mcp_entry": entry if mode in {"both", "mcp"} else None,
        "preserved_mcp_servers": existing_servers,
        "written": written,
        "bridge_running": bridge["running"],
        "bridge_port": bridge["port"],
        "targets": bridge["targets"],
        "next_steps": next_steps,
    }


def format_init_workbuddy_report(report: dict) -> str:
    tag = " (dry-run)" if report.get("dry_run") else ""
    lines = [f"WorkBuddy setup{tag}: {report['workbuddy_dir']} (mode={report['mode']})"]
    if report.get("skill_path"):
        lines.append(f"  Skill: {report['skill_path']}")
    if report.get("mcp_path"):
        lines.append(f"  MCP:   {report['mcp_path']} (entry 'harmony-use')")
    lines.append(
        f"  Bridge: {'running' if report.get('bridge_running') else 'not running'}"
        + (f" on port {report['bridge_port']}" if report.get("bridge_port") else "")
    )
    for step in report.get("next_steps") or []:
        lines.append(f"  Next: {step}")
    return "\n".join(lines)
