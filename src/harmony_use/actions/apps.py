from __future__ import annotations

import json
import uuid

from harmony_use.errors import CommandExecutionError, ValidationError
from harmony_use.perception.windows import parse_windows
from harmony_use.safety.guard import require_device_admin
from harmony_use.transport.base import shell_readonly


def _validate_arg(value: str, name: str, *, allow_spaces: bool = False) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{name} must be a non-empty string")
    if value.startswith("-"):
        raise ValidationError(f"{name} must not start with '-': {value!r}")
    if not allow_spaces and any(ch.isspace() for ch in value):
        raise ValidationError(f"{name} must not contain whitespace: {value!r}")
    return value


def parse_app_bundles(text, keyword=None):
    apps = []
    for line in text.splitlines():
        s = line.strip()
        if (
            not s
            or s.startswith("ID:")
            or s.endswith(":")
            or s.lower().startswith("[fail]")
            or any(ch.isspace() for ch in s)
        ):
            continue
        if keyword is None or keyword.lower() in s.lower():
            apps.append(s)
    return apps


def list_apps(transport, keyword=None):
    r = shell_readonly(transport, ["bm", "dump", "-a"], check=True)
    return parse_app_bundles(r.stdout, keyword=keyword)


def bundle_info(transport, bundle_name: str, timeout: float = 30.0) -> dict:
    """Read the JSON object following the bundle header in bm dump -n."""
    _validate_arg(bundle_name, "bundle_name")
    r = shell_readonly(transport, ["bm", "dump", "-n", bundle_name], timeout=timeout)
    start = r.stdout.find("{")
    if start < 0:
        raise CommandExecutionError(
            "bm dump output did not contain JSON",
            command=f"bm dump -n {bundle_name}",
            returncode=r.returncode,
            stdout=r.stdout,
            stderr=r.stderr,
        )
    try:
        data = json.loads(r.stdout[start:])
    except json.JSONDecodeError as e:
        raise CommandExecutionError(f"invalid bm JSON: {e}")
    if not isinstance(data, dict):
        raise CommandExecutionError("expected a bm bundle object")
    return data


def resolve_main_ability(transport, bundle_name):
    data = bundle_info(transport, bundle_name)
    for mod in data.get("hapModuleInfos", []):
        if mod.get("mainElementName"):
            return mod["mainElementName"]
    abilities = data.get("abilityInfos", [])
    if abilities and abilities[0].get("name"):
        return abilities[0]["name"]
    raise CommandExecutionError(f"could not resolve main ability for {bundle_name}")


def launch_app(transport, bundle_name, ability_name=None):
    ability = ability_name or resolve_main_ability(transport, bundle_name)
    return transport.shell(["aa", "start", "-b", bundle_name, "-a", ability])


def stop_app(transport, bundle_name):
    return transport.shell(["aa", "force-stop", bundle_name])


def install_app(transport, path: str, replace: bool = True, *, guard=None):
    require_device_admin(guard, "install_app")
    _validate_arg(path, "path", allow_spaces=True)
    if getattr(transport, "transport_kind", "") == "server":
        remote_tmp = f"/data/local/tmp/hu_install_{uuid.uuid4().hex[:8]}.hap"
        transport.send_file(path, remote_tmp, timeout=120.0)
        try:
            bm_argv = ["bm", "install"]
            if replace:
                bm_argv.append("-r")
            bm_argv.extend(["-p", remote_tmp])
            return transport.shell(bm_argv, check=True, timeout=120.0)
        finally:
            transport.shell(["rm", "-f", remote_tmp], check=False)
    argv = ["install"]
    if replace:
        argv.append("-r")
    argv.append(path)
    return transport.host_command(argv, check=True, timeout=120.0)


def uninstall_app(transport, bundle_name: str, *, guard=None):
    require_device_admin(guard, "uninstall_app")
    _validate_arg(bundle_name, "bundle_name")
    return transport.host_command(["uninstall", bundle_name], check=True)


def top_app(transport) -> str:
    res = shell_readonly(
        transport,
        ["hidumper", "-s", "WindowManagerService", "-a", "-a"],
        check=False,
    )
    windows = parse_windows(res.stdout)
    focused = next((w for w in windows if w.focused), None)
    if focused is not None:
        return focused.name
    for line in res.stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith("Focus window:"):
            val = stripped.split(":", 1)[1].strip()
            if val:
                return val
    return "Unknown"


def app_info(transport, bundle_name: str) -> str:
    _validate_arg(bundle_name, "bundle_name")
    res = shell_readonly(transport, ["bm", "dump", "-n", bundle_name], check=True)
    return res.stdout
