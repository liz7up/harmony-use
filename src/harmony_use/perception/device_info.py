from __future__ import annotations

import re

from harmony_use.models import DeviceInfo, DeviceType, DisplayInfo, CursorInfo
from harmony_use.transport.base import shell_batch_readonly, shell_readonly


DEVICE_PROP_KEYS = (
    "const.product.devicetype",
    "const.product.model",
    "const.ohos.apiversion",
    "const.ohos.fullname",
)


def device_props_script() -> str:
    return (
        f"for k in {' '.join(DEVICE_PROP_KEYS)}; do "
        'printf \'%s=%s\\n\' "$k" "$(param get "$k" 2>/dev/null)"; '
        "done"
    )


def parse_device_props(text: str) -> dict[str, str]:
    props = {}
    for line in text.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            props[key.strip()] = value.strip()
        elif ":" in line:
            key, value = line.split(":", 1)
            props[key.strip()] = value.strip()
    return props


def get_device_props(transport):
    result = shell_readonly(transport, ["sh", "-c", device_props_script()], check=False)
    return parse_device_props(result.stdout)


def device_type_from_props(props):
    raw = props.get("const.product.devicetype", "default").strip().lower()
    if raw in {"2in1", "pc", "desktop", "laptop"}:
        return DeviceType.PC
    if raw == "tablet":
        return DeviceType.TABLET
    if raw in {"phone", "default"}:
        return DeviceType.PHONE
    return DeviceType.OTHER


def parse_dms_displays(text):
    displays = []
    current = None
    vals = {}

    def finish():
        nonlocal current, vals
        if current is not None and "width" in vals and "height" in vals:
            displays.append(
                DisplayInfo(
                    current,
                    vals["width"],
                    vals["height"],
                    vals.get("density", 1.0),
                    vals.get("rotation", 0),
                    vals.get("name", ""),
                )
            )

    for line in text.splitlines():
        m = re.match(r"-+\s*Screen ID:\s*(\d+)\s*-+", line.strip())
        if m:
            finish()
            current = int(m.group(1))
            vals = {}
            continue
        if current is None:
            continue
        s = line.strip()
        for label, key, typ in (
            ("Width:", "width", int),
            ("Height:", "height", int),
            ("Density:", "density", float),
            ("Rotation:", "rotation", int),
        ):
            if s.startswith(label):
                try:
                    vals[key] = typ(s[len(label) :].strip())
                except ValueError:
                    pass
        if s.startswith("Name:"):
            vals["name"] = s[5:].strip()
    finish()
    return displays


def parse_mmi_displays(text):
    displays = []
    in_table = False
    for line in text.splitlines():
        if "Display Info" in line:
            in_table = True
            continue
        if "Cursor Info" in line:
            in_table = False
        if not in_table or not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 6 or not cells[0].isdigit():
            continue
        try:
            displays.append(
                DisplayInfo(
                    int(cells[0]),
                    int(cells[3]),
                    int(cells[4]),
                    1.0,
                    0,
                    cells[6] if len(cells) > 6 else "",
                )
            )
        except ValueError:
            pass
    return displays


def list_displays(transport, timeout=30.0):
    try:
        r = shell_readonly(
            transport,
            ["hidumper", "-s", "DisplayManagerService", "-a", "-a"],
            timeout=timeout,
            check=False,
        )
        ds = parse_dms_displays(r.stdout)
        if ds:
            return ds
    except Exception:
        pass
    r = shell_readonly(
        transport,
        ["hidumper", "-s", "MultimodalInput", "-a", "-c"],
        timeout=timeout,
        check=False,
    )
    return parse_mmi_displays(r.stdout)


def parse_cursor_info(text):
    lines = text.splitlines()
    in_cursor = False
    for line in lines:
        if "Cursor Info" in line:
            in_cursor = True
            continue
        if in_cursor and line.strip().startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if (
                len(cells) >= 6
                and cells[0].isdigit()
                and cells[2].lstrip("-").isdigit()
            ):
                return CursorInfo(
                    x=int(cells[2]),
                    y=int(cells[3]),
                    pid=int(cells[4]),
                    window_id=int(cells[5]),
                    visible=cells[0] == "1",
                    has_pointer=cells[1] == "1",
                )
    return None


def get_cursor_info(transport):
    r = shell_readonly(transport, ["hidumper", "-s", "MultimodalInput", "-a", "-c"], check=False)
    return parse_cursor_info(r.stdout)


def parse_last_input_times(text):
    out = {}
    for m in re.finditer(r"Display\s+(\d+),\s*lastInputTime:(\d+)\(us\)", text):
        out[int(m.group(1))] = int(m.group(2))
    return out


def get_last_input_time_us(transport, display_id=0, *, timeout=30.0):
    r = shell_readonly(
        transport, ["hidumper", "-s", "MultimodalInput", "-a", "-L"],
        timeout=timeout, check=False,
    )
    times = parse_last_input_times(r.stdout)
    return times.get(display_id, 0)


def get_device_info(transport, timeout=30.0):
    results = shell_batch_readonly(
        transport,
        [
            device_props_script(),
            "hidumper -s DisplayManagerService -a -a",
        ],
        timeout=timeout,
    )
    props = parse_device_props(results[0].stdout)
    ds = parse_dms_displays(results[1].stdout)
    if not ds:
        r = shell_readonly(
            transport,
            ["hidumper", "-s", "MultimodalInput", "-a", "-c"],
            timeout=timeout,
            check=False,
        )
        ds = parse_mmi_displays(r.stdout)
    return DeviceInfo(
        target=transport.target,
        device_type=device_type_from_props(props),
        model=props.get("const.product.model", "unknown"),
        api_version=props.get("const.ohos.apiversion", ""),
        os_name=props.get("const.ohos.fullname", "OpenHarmony"),
        displays=ds,
    )
