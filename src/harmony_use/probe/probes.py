"""Hardware-in-the-loop capability probes.

Each probe verifies one device capability and returns a ProbeResult whose
status is YES (capability works), NO (positively verified broken/absent),
UNKNOWN (inconclusive), or SKIP (preconditions missing). Probes never raise;
a crashing probe is a bug in the harness, not a device verdict, and is
reported as UNKNOWN.

Levels:
- L0: read-only, always safe.
- L1: controlled input injection against the harmony-use probe-helper app
  (helpers/helper_app). Skipped cleanly when the helper is not installed.
- L2: deeper behavioral probes engineered to be side-effect free.
"""

from __future__ import annotations

import time

from harmony_use.models import DeviceType
from harmony_use.probe.models import NO, SKIP, UNKNOWN, YES, ProbeResult

HELPER_DEFAULT = "org.harmonyuse.helper/EntryAbility"
HELPER_ENV = "HARMONY_USE_HELPER"

# Tree-text protocol spoken by the probe-helper app (helpers/helper_app).
PREFIX_CLICK = "PROBE_CLICK_COUNT:"
PREFIX_MOUSE = "PROBE_MOUSE:"
PREFIX_HOVER = "PROBE_HOVER:"
PREFIX_KEY = "PROBE_KEY:"
PREFIX_TEXT = "PROBE_TEXT:"
PREFIX_ITEM = "PROBE_ITEM_"
INPUT_MARKER = "PROBE_INPUT"


def _focused_id(device, display_id):
    ids = [
        w.window_id for w in device.windows()
        if w.display_id == display_id and w.focused and w.visible
    ]
    return ids[0] if len(ids) == 1 else None


def _tree_texts(device, ctx):
    bundle = helper_spec(ctx).partition("/")[0]
    tree = device.ui_tree(
        display_id=ctx.get("display_id", 0), max_elements=400, update_refs=False
    )
    # A layout can include a background app. Never act on an obscured
    # helper or a different app that happens to contain PROBE_* strings.
    focused = _focused_id(device, tree.display_id)
    return [
        (e.text or "", e) for e in tree.elements
        if focused is not None and e.window_id == focused and e.bundle_name == bundle
    ]


def _find_text(texts, prefix):
    for text, element in texts:
        if text.strip().startswith(prefix):
            return text.strip(), element
    return None, None


def _center(element):
    b = element.bounds
    return b.x + b.width // 2, b.y + b.height // 2


def _is_dry_run(device) -> bool:
    guard = getattr(device, "guard", None)
    config = getattr(guard, "config", None)
    return bool(getattr(config, "dry_run", False))


def probe_meta(probe_id, title, level, *, device_types=None):
    def deco(fn):
        def wrapper(device, ctx):
            try:
                if level == "L1" and _is_dry_run(device):
                    status, evidence = SKIP, "skipped in dry-run mode"
                elif device_types and device.info().device_type not in device_types:
                    status, evidence = SKIP, "not applicable to this device type"
                elif level == "L1" and not ctx.get("helper_ready"):
                    status, evidence = SKIP, "requires an active probe helper session"
                else:
                    status, evidence = fn(device, ctx)
            except Exception as exc:  # harness failure, never a device verdict
                status, evidence = UNKNOWN, f"probe harness error: {exc}"
            return ProbeResult(probe_id, title, level, status, evidence)

        wrapper.meta = (probe_id, title, level)
        wrapper.__name__ = fn.__name__
        return wrapper

    return deco


# ---------------------------------------------------------------------------
# L0 — read-only probes
# ---------------------------------------------------------------------------


@probe_meta("shell-exec", "hdc shell command execution", "L0")
def _probe_shell(device, ctx):
    result = device.transport.shell(["echo", "hu-probe"], check=False)
    if result.returncode == 0 and "hu-probe" in result.stdout:
        return YES, "echo round-trip ok"
    return NO, f"rc={result.returncode} stderr={result.stderr.strip()[:120]}"


@probe_meta("device-params", "device parameters readable (param get)", "L0")
def _probe_params(device, ctx):
    info = device.info(refresh=True)
    if info.model and info.api_version:
        return YES, f"model={info.model} api={info.api_version} os={info.os_name}"
    return NO, "param get returned empty model/api_version"


@probe_meta("display-info", "display geometry + density readable (DMS)", "L0")
def _probe_display(device, ctx):
    displays = device.displays(refresh=True)
    if displays and displays[0].width and displays[0].density:
        d = displays[0]
        return YES, f"{d.width}x{d.height} density={d.density} ({len(displays)} display(s))"
    return NO, "DisplayManagerService dump did not yield width/density"


@probe_meta("snapshot-display", "screenshot capture (snapshot_display)", "L0")
def _probe_snapshot(device, ctx):
    shot = device.screenshot(display_id=ctx.get("display_id", 0), max_width=320)
    if shot.data[:2] == b"\xff\xd8" and shot.width > 0:
        return YES, f"jpeg {shot.width}x{shot.height}"
    return NO, "capture did not produce a valid jpeg"


@probe_meta("dump-layout", "accessibility tree dump (uitest dumpLayout)", "L0")
def _probe_layout(device, ctx):
    tree = device.ui_tree(
        display_id=ctx.get("display_id", 0), max_elements=50, update_refs=False
    )
    if tree.elements:
        return YES, f"{len(tree.elements)} compact elements"
    return NO, "dumpLayout produced no elements"


@probe_meta("window-list", "window enumeration (WindowManagerService)", "L0")
def _probe_windows(device, ctx):
    windows = device.windows()
    visible = [w for w in windows if w.visible]
    if visible:
        return YES, f"{len(visible)} visible / {len(windows)} total windows"
    return NO, "no visible windows parsed from WMS dump"


@probe_meta("pasteboard-read", "clipboard metadata readable (PasteboardService)", "L0")
def _probe_pasteboard(device, ctx):
    from harmony_use.clipboard.base import parse_clipboard_info

    result = device.transport.shell(
        ["hidumper", "-s", "PasteboardService", "-a", "--data"], check=False
    )
    out = result.stdout or ""
    low = out.lower()
    if result.returncode != 0 or not any(
        marker in low
        for marker in ("pasteboard", "owner", "record count", "no copy data")
    ):
        return NO, "PasteboardService dump unavailable or unparsable"
    info = parse_clipboard_info(out)
    return YES, f"records={info.record_count} mime_types={info.mime_types or 'n/a'}"


@probe_meta("multimodal-input", "cursor + input timestamps (MultimodalInput)", "L0")
def _probe_mmi(device, ctx):
    cursor = device.cursor()
    if cursor is not None:
        return YES, f"cursor=({cursor.x},{cursor.y}) visible={cursor.visible}"
    return NO, "MultimodalInput dump did not yield cursor info"


# ---------------------------------------------------------------------------
# L2 — deeper probes engineered to be side-effect free
# ---------------------------------------------------------------------------


@probe_meta(
    "key-release-cross-process",
    "keyboard keys can be released from a different process than pressed",
    "L2",
)
def _probe_key_xproc(device, ctx):
    if _is_dry_run(device):
        return SKIP, "skipped in dry-run mode"
    # Side-effect free: emitting key-up for a key that was never pressed.
    # If uinput rejects it ("please press the key first"), key state is
    # tracked per process, so cross-process release is impossible — the
    # capability is absent. No key is ever pressed down by this probe.
    result = device.transport.shell(
        ["uinput", "-K", "-u", "2047"], check=False
    )
    out = (result.stdout + " " + result.stderr).strip()
    if "please press" in out.lower():
        return NO, f"key-up rejected ({out[:100]}); key state is per-process"
    if result.returncode == 0:
        return YES, f"key-up without prior press accepted: {out[:100] or 'silent'}"
    return UNKNOWN, f"rc={result.returncode} out={out[:120]}"


@probe_meta(
    "mouse-single-c-click",
    "single-command uinput -M -c click delivers clicks",
    "L2",
)
def _probe_single_c_help(device, ctx):
    # Strictly side-effect free: inspect uinput help output instead of
    # emitting a live `-M -c 0` click at the current cursor position.
    result = device.transport.shell(["uinput", "-M", "-?"], check=False)
    out = (result.stdout + " " + result.stderr).strip()
    if "-c" in out:
        return UNKNOWN, (
            "-c listed in uinput help; delivery can only be judged with the "
            "helper target — see L1 click-single-c-delivery"
        )
    if out:
        return NO, f"-c not listed in uinput help: {out[:100]}"
    return UNKNOWN, "uinput help returned no output"


# ---------------------------------------------------------------------------
# L1 — controlled write probes against the helper app
# ---------------------------------------------------------------------------


def helper_spec(ctx):
    return ctx.get("helper") or HELPER_DEFAULT


def helper_availability(device, ctx):
    """Return (bundle, ability, problem). problem is None when launchable."""
    spec = helper_spec(ctx)
    bundle, _, ability = spec.partition("/")
    if not bundle:
        return bundle, ability, "empty helper spec"
    try:
        apps = device.list_apps(keyword=bundle)
    except Exception as exc:
        return bundle, ability, f"list_apps failed: {exc}"
    if bundle not in apps:
        return (
            bundle,
            ability,
            f"{bundle} not installed — build helpers/helper_app (see its README)",
        )
    return bundle, ability or None, None


_MOUSE = (DeviceType.PC,)
_TOUCH = (DeviceType.PHONE, DeviceType.TABLET)


@probe_meta("tap-delivery", "touch tap reaches app controls", "L1", device_types=_TOUCH)
def _probe_tap(device, ctx):
    return _click_delivery(device, ctx, "tap")


@probe_meta(
    "click-paired-delivery",
    "paired-sequence click reaches app controls",
    "L1",
    device_types=_MOUSE,
)
def _probe_click_paired(device, ctx):
    return _click_delivery(device, ctx, "paired")


@probe_meta(
    "click-single-c-delivery",
    "single-command -M -c click reaches app controls (build-dependent!)",
    "L1",
    device_types=_MOUSE,
)
def _probe_click_single_c(device, ctx):
    return _click_delivery(device, ctx, "-M -c")


def _click_delivery(device, ctx, kind):
    before_texts = _tree_texts(device, ctx)
    before, element = _find_text(before_texts, PREFIX_CLICK)
    if before is None:
        return UNKNOWN, f"helper click counter ({PREFIX_CLICK}…) not visible in tree"
    try:
        count_before = int(before[len(PREFIX_CLICK):].strip() or "0")
    except ValueError:
        return UNKNOWN, "counter unparsable before click"
    display_id = ctx.get("display_id", 0)
    x, y = _center(element)
    if kind == "tap":
        device.tap(x, y, display_id=display_id)
    elif kind == "paired":
        device.click(x, y, display_id=display_id)
    else:
        device.transport.shell(
            ["uinput", "-D", str(display_id), "-M", "-m", str(x), str(y), "-c", "0"],
            check=False,
        )
    time.sleep(0.8)
    after, _ = _find_text(_tree_texts(device, ctx), PREFIX_CLICK)
    if after is None:
        return UNKNOWN, "counter text missing after click"
    try:
        count_after = int(after[len(PREFIX_CLICK):].strip() or "0")
    except ValueError:
        return UNKNOWN, f"counter unparsable after click: {after!r}"
    if count_after == count_before + 1:
        return YES, f"{kind} incremented counter {count_before} -> {count_after}"
    if count_after != count_before:
        return UNKNOWN, "unexpected helper counter change"
    return NO, f"{kind} click did not increment counter ({count_before} -> {count_after})"


@probe_meta("inputtext-ascii", "uitest inputText delivers ASCII text", "L1")
def _probe_input_ascii(device, ctx):
    return _inputtext_delivery(device, ctx, "huabc123", "ascii")


@probe_meta(
    "inputtext-utf8",
    "uitest inputText delivers UTF-8 (Chinese) text",
    "L1",
)
def _probe_input_utf8(device, ctx):
    return _inputtext_delivery(device, ctx, "探针中文", "utf8")


def _inputtext_delivery(device, ctx, text, label):
    texts = _tree_texts(device, ctx)
    before, _ = _find_text(texts, PREFIX_TEXT)
    if before is None or text in before[len(PREFIX_TEXT):]:
        return UNKNOWN, "missing or prefilled text mirror"
    field = None
    for content, element in texts:
        if INPUT_MARKER in (content or "") or INPUT_MARKER in (element.hint or ""):
            field = element
            break
    if field is None:
        return UNKNOWN, f"helper input field ({INPUT_MARKER}) not visible"
    x, y = _center(field)
    try:
        device.type_text(text, x=x, y=y, display_id=ctx.get("display_id", 0), mode="uitest")
    except Exception as exc:
        return UNKNOWN, f"type_text raised: {exc}"
    time.sleep(0.8)
    mirror, _ = _find_text(_tree_texts(device, ctx), PREFIX_TEXT)
    if mirror is None:
        return UNKNOWN, f"helper mirror text ({PREFIX_TEXT}…) not visible"
    content = mirror[len(PREFIX_TEXT):].strip()
    if content in (text, before[len(PREFIX_TEXT):] + text):
        return YES, f"{label} round-trip verified in mirror"
    return NO, f"{label} mismatch in helper mirror"


@probe_meta("swipe-scroll", "swipe scrolls content", "L1")
def _probe_swipe_scroll(device, ctx):
    display_id = ctx.get("display_id", 0)

    def visible_items():
        return [
            (text.strip(), element.bounds.center)
            for text, element in _tree_texts(device, ctx)
            if text.strip().startswith(PREFIX_ITEM)
        ]

    rows = visible_items()
    if len(rows) < 2:
        return UNKNOWN, "helper list items not visible"
    before = [name for name, _ in rows]
    x, top = rows[0][1]
    bottom = rows[-1][1][1]
    if bottom <= top:
        return UNKNOWN, "cannot determine helper list bounds"
    device.swipe(x, min(top + 400, bottom), x, top, velocity=600, display_id=display_id)
    time.sleep(0.8)
    after = [name for name, _ in visible_items()]
    if not after:
        return UNKNOWN, "helper list missing after swipe"
    if after != before:
        return YES, f"visible items changed ({before[0].strip()}… -> {after[0].strip()}…)"
    return NO, "visible items unchanged after swipe"


@probe_meta("keyevent-delivery", "keyEvent reaches the focused window", "L1")
def _probe_keyevent(device, ctx):
    display_id = ctx.get("display_id", 0)
    texts = _tree_texts(device, ctx)
    before, pad = _find_text(texts, PREFIX_KEY)
    if before == PREFIX_KEY + "code=2017":
        return UNKNOWN, "key pad already showed key a before injection"
    if pad is None:
        return UNKNOWN, f"helper key pad ({PREFIX_KEY}…) not visible"
    x, y = _center(pad)
    device.click(x, y, display_id=display_id)  # focus the pad area first
    time.sleep(0.4)
    if _focused_id(device, display_id) != pad.window_id:
        return UNKNOWN, "helper lost focus before key injection"
    device.press_key("a", display_id=display_id)
    time.sleep(0.8)
    mirror, _ = _find_text(_tree_texts(device, ctx), PREFIX_KEY)
    if mirror == PREFIX_KEY + "code=2017":  # KEYCODE_A = 2017
        return YES, f"keyEvent visible in helper: {mirror[:60]}"
    if mirror:
        return UNKNOWN, f"key pad text did not confirm key a: {mirror[:60]}"
    return UNKNOWN, "key pad text missing after key injection"


@probe_meta("hover-event", "mouse hover events reach app UI (PC)", "L1", device_types=_MOUSE)
def _probe_hover(device, ctx):
    display_id = ctx.get("display_id", 0)
    texts = _tree_texts(device, ctx)
    _, pad = _find_text(texts, PREFIX_HOVER)
    if pad is None:
        return UNKNOWN, f"helper hover pad ({PREFIX_HOVER}…) not visible"
    x, y = _center(pad)
    device.hover(x, y, display_id=display_id)
    time.sleep(0.8)
    mirror, _ = _find_text(_tree_texts(device, ctx), PREFIX_HOVER)
    if mirror and "yes" in mirror.lower():
        return YES, f"hover observed: {mirror[:60]}"
    if mirror:
        return NO, f"hover not observed after mouse move: {mirror[:60]}"
    return UNKNOWN, "hover pad text missing after move"


@probe_meta("right-click-event", "right mouse button reaches app UI (PC)", "L1", device_types=_MOUSE)
def _probe_rightclick(device, ctx):
    display_id = ctx.get("display_id", 0)
    texts = _tree_texts(device, ctx)
    _, pad = _find_text(texts, PREFIX_MOUSE)
    if pad is None:
        return UNKNOWN, f"helper mouse pad ({PREFIX_MOUSE}…) not visible"
    x, y = _center(pad)
    device.click(x, y, button="right", display_id=display_id)
    time.sleep(0.8)
    mirror, _ = _find_text(_tree_texts(device, ctx), PREFIX_MOUSE)
    if mirror and ("btn=right" in mirror or "right" in mirror):
        return YES, f"right button observed: {mirror[:60]}"
    if mirror:
        return NO, f"no right-button report after click: {mirror[:60]}"
    return UNKNOWN, "mouse pad text missing after right click"


REGISTRY = [
    _probe_shell,
    _probe_params,
    _probe_display,
    _probe_snapshot,
    _probe_layout,
    _probe_windows,
    _probe_pasteboard,
    _probe_mmi,
    _probe_key_xproc,
    _probe_single_c_help,
    _probe_tap,
    _probe_click_paired,
    _probe_click_single_c,
    _probe_swipe_scroll,
    _probe_keyevent,
    _probe_input_ascii,
    _probe_input_utf8,
    _probe_hover,
    _probe_rightclick,
]

LEVEL_ORDER = {"L0": 0, "L1": 1, "L2": 2}


def probe_level(probe):
    return probe.meta[2]


def probes_for_level(max_level):
    ceiling = LEVEL_ORDER.get(max_level.upper(), 0)
    return [p for p in REGISTRY if LEVEL_ORDER[probe_level(p)] <= ceiling]
