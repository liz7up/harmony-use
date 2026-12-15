# harmony-use

[English](README.md) | [中文](README_ZH.md)

Computer-use toolkit for **HarmonyOS PC, tablet, and phone**. It gives Python programs, command-line users, and MCP-compatible AI agents structured access to:

- device and display information
- window and cursor inspection
- scaled screenshots
- accessibility UI trees
- mouse, touch, keyboard, and text input
- application launch and stop operations

`harmony-use` is designed around the OpenHarmony developer tools already present on a device. It has **no required third-party Python runtime dependencies**: the core package and MCP server use only the Python 3.10+ standard library. Pillow is an optional `vision` extra used only for numbered visual grounding, image cropping, and pixel-diff helpers; it is not required by the core package or MCP server.

> [Download 0.4.0](https://github.com/liz7up/harmony-use/releases/tag/v0.4.0). See [installation](#installation), [12 examples](examples/README.md), [changes](CHANGELOG.md), [contributing](CONTRIBUTING.md) and [private reporting](SECURITY.md).

## Phone demo

After installation, set `HARMONY_TARGET` to your phone's HDC ID. This live run on 2026-12-13 checked the JPEG and counted controls without saving the image or printing labels.

```console
$ python examples/phone_demo.py --target "$HARMONY_TARGET"
SGT-AL10 | OpenHarmony-7.0.0.130 | API 26
Display 1320x2848 | preview 320x690
UI elements 50 (limit 50) | clickable 13
Live read-only capture
```

Counts depend on the visible screen. Try `python examples/phone_demo.py --dry-run` offline or `python examples/mcp_roundtrip.py --dry-run` to inspect a local MCP exchange. Read the [privacy notes](docs/privacy.md) before recording a session.

## Safety model

Automation can control a real desktop. The package therefore includes:

- blocked high-risk keycodes by default: Meta/Super/Win, right Meta, Power, and Sleep
- device-admin actions (`connect`, `disconnect`, `install`, `uninstall`, `push`, `pull`, `fport`, `fport-rm`) disabled by default; opt in explicitly via `--allow-device-admin`, `HARMONY_ALLOW_DEVICE_ADMIN=1`, or `SafetyConfig(allow_device_admin=True)`
- privacy-filtered `hilog` retrieval (requires a non-empty `tag` or `domain`, capped at 200 lines)
- `--dry-run` support for validating command construction without injecting input
- optional human-in-the-loop guard (`--hitl-guard`) that detects physical input activity after an automated action
- strict shell argument serialization through `shlex.join`
- coordinate spaces: physical pixels, screenshot/logical pixels, or normalized coordinates

Always review agent actions before enabling blocked keys or running unattended automation.

## Requirements

1. Python 3.10 or newer.
2. OpenHarmony/HarmonyOS `hdc` command-line tool on the host.
3. Developer mode and HDC authorization on the target device.

The transport looks for `hdc` in this order:

1. explicit `--hdc` / `hdc_path`
2. `HARMONY_HDC_PATH` or `HDC_PATH`
3. `HDC_HOME`
4. `hdc` on `PATH`
5. standard locations under `DEVECO_SDK_HOME` / `DEVECO_STUDIO_HOME`
6. common portable tool locations in the user's home directory

## Installation

With one authorized device connected, run the following in a macOS or Linux shell. On Windows PowerShell, create the environment with `py -m venv .venv` and activate it with `.venv\Scripts\Activate.ps1`.

```bash
git clone https://github.com/liz7up/harmony-use.git
cd harmony-use
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
harmony-use doctor
```

With uv, you can also run `uvx --from . harmony-use doctor` from the checkout. Check both entry points with `harmony-use --version` and `harmony-use-mcp --version`.

When you see **Ready for read-only capture**, check the model and run the printed screenshot command. It pins the selected target and saves `shot.jpeg` in the current directory. For a single device you can also run `harmony-use screenshot --out shot.jpeg`.

### First-run checks

- **No device** — check `hdc list targets -v`, unlock the device and accept the debugging prompt. If HDC is missing, set `HARMONY_HDC_PATH` to the executable.
- **Multiple devices** — run `harmony-use devices --json`, then `harmony-use doctor --target TARGET_ID`. To keep the same device across commands, use `export HARMONY_TARGET=TARGET_ID`. A single loopback target (`127.0.0.1:*`) takes priority among multiple devices by default. Explicitly select the phone when a local PC is also connected.
- **Optional features** — missing Pillow or Helper produces a warning. For image annotations, crops and diffs, install `python -m pip install ".[vision]"`. Only the [Helper](helpers/helper_app/) installation is checked. Input delivery needs a separate L1 probe.
- **MCP** — follow the [stdio setup](#mcp-server) and call `get_device_info` to confirm the model.

`doctor` verifies shell access and temporarily captures a scaled screenshot and accessibility layout. It sends no input and leaves the clipboard alone. Reports omit pixels and UI text. Redact local paths and device identifiers before sharing.

`harmony-use doctor --json` returns `ok`, per-check results and `next_steps`. Exit code 0 means no blocking failures, 1 means setup needs attention, and 2 indicates invalid CLI usage.

For development, use `python -m pip install -e .` or run `PYTHONPATH=src python3 -m harmony_use doctor` directly. If build requirements are already available offline, use `python -m pip install --no-build-isolation --no-deps -e .`.

## Quick verification

For a deeper read-only check, run `harmony-use selftest --json`.

It checks target discovery, device properties, displays, windows, cursor availability, monotonic input timestamps, a scaled temporary screenshot, and accessibility layout capture. Temporary device files are removed.

## CLI examples

```bash
# List hdc targets
harmony-use devices --json

# Device information
harmony-use info --json

# Save a screenshot scaled to 1280px wide (use --full-res for physical_width x physical_height; --path is an alias for --out)
harmony-use screenshot --out shot.jpeg --max-width 1280
harmony-use screenshot --path shot.jpeg --full-res

# Dump a compact accessibility tree (default text output; --max-elements 0 for unlimited; --window accepts ID or name)
harmony-use ui-tree --max-elements 80
harmony-use ui-tree --window browser0 --no-merge-windows --max-elements 0

# Dump structured JSON and optionally save the raw accessibility payload
harmony-use ui-tree --json --raw-out raw-layout.json

# Capture native-resolution pixels instead of the default 1280px-wide scaling
harmony-use screenshot --out full.jpeg --full-res

# List visible windows, or include hidden windows
harmony-use windows --json
harmony-use windows --all --json

# Show the currently focused window, or focus by ID / exact name / unique substring (--activate launches/raises occluded apps)
harmony-use focus --json
harmony-use focus 72
harmony-use focus browser0 --activate

# Dry-run a right double-click at physical display coordinates
harmony-use --dry-run click 640 400 --button right --clicks 2 --json

# Move pointer, drag, and scroll
harmony-use hover 640 400
harmony-use drag 100 100 600 600 --duration-ms 700
harmony-use scroll 640 400 --direction up --amount 5

# Touch input (useful on tablets/phones)
harmony-use tap 500 900
harmony-use swipe 500 1200 500 300 --velocity 800

# Keyboard input
harmony-use key ctrl+shift+p
harmony-use key shift tab
harmony-use key enter
harmony-use keys --json

# Type UTF-8 text; newlines are sent as Enter between lines
harmony-use type "hello world"
harmony-use type --at 500 300 --submit "第一行
第二行"

# Applications
harmony-use apps --keyword settings
harmony-use launch com.example.app --ability com.example.app.MainAbility
harmony-use stop com.example.app
harmony-use top-app
harmony-use app-info com.example.app

# Read-only device diagnostics
harmony-use status
harmony-use fport-ls --json
harmony-use hilog --tag MyApp --level E --lines 100

# Gated device-admin management (requires --allow-device-admin or HARMONY_ALLOW_DEVICE_ADMIN=1)
harmony-use --allow-device-admin connect 192.0.2.10:5555
harmony-use --allow-device-admin disconnect 192.0.2.10:5555
harmony-use --allow-device-admin install entry.hap
harmony-use --allow-device-admin uninstall com.example.app
harmony-use --allow-device-admin push local.txt /data/local/tmp/local.txt
harmony-use --allow-device-admin pull /data/local/tmp/local.txt ./out.txt
harmony-use --allow-device-admin fport tcp:8080 tcp:8080
harmony-use --allow-device-admin fport tcp:8080 tcp:8080 --reverse
harmony-use --allow-device-admin fport-rm tcp:8080 tcp:8080
```

Global options include `--target`, `--display`, `--hdc`, `--transport cli|auto|server`, `--server-port`, `--json`, `--dry-run`, `--allow-blocked-keys`, `--allow-device-admin`, and `--hitl-guard`.

## Python SDK examples

```python
from harmony_use import connect, SafetyConfig

device = connect(safety=SafetyConfig(hitl_guard=True))  # optional: transport="auto"
print(device.info().to_dict())

shot = device.screenshot(max_width=1280, save_path="screen.jpeg")
print(shot.width, shot.height, shot.mapper.to_dict())

# Coordinates measured on the scaled screenshot are mapped back to physical pixels.
device.click(640, 426, coord_space="screenshot")

# Accessibility-tree driven interaction.
tree = device.ui_tree(max_elements=200)
print(tree.to_compact_text())
device.click_element(text="OK")

# Keyboard and text.
device.press_key("ctrl+shift+p")
device.type_text("hello\nworld")

# Applications.
for bundle in device.list_apps("settings"):
    print(bundle)
```

Coordinate spaces:

- `physical` (SDK/CLI default): display-local physical pixels
- `screenshot` or `logical` (MCP pointer-tool default): pixels in the latest scaled screenshot
- `normalized`: 0–1000 range along each display axis

### Focus, element clicks and scrolling

- `focus_window` checks the title-bar point for known obstructions, clicks at most once and checks the focused window on that display. A blocked point or unconfirmed focus raises `WindowFocusError` (CLI nonzero exit, MCP `isError=true`). Pass `--activate` (CLI `focus <window> --activate`, MCP `activate=true`) to resolve the occluded window's bundle via `/proc/<pid>/cmdline` and launch/raise it, then verify focus. A planned dry-run click has `verified=false`.
- `type --submit` waits briefly after typing/pasting and dispatches Enter best-effort without verifying navigation (`submit_verified: false`); use `Locator.fill` + `expect`/`wait-change` when verification is required.
- Low-level `harmony_use.actions.apps` and `harmony_use.actions.management` admin functions (`install_app`, `uninstall_app`, `connect_wireless`, `disconnect_wireless`, `push_file`, `pull_file`, `forward_port`, `remove_port_forward`) enforce `guard=` fail-closed and raise `BlockedActionError` unless `SafetyConfig(allow_device_admin=True)` or an enabled `SafetyGuard` is passed.
- `click_element` reads a fresh layout. Supply either text or a ref. Text prefers a unique clickable match. A ref from the latest UI tree or numbered screenshot is matched by window, app, control type, ID and labels. If it disappeared, changed or cannot be uniquely identified, inspect the UI again. A layout can still change between capture and input.
- Within an SDK or MCP session, the last observation supplies the display and query filters. With no previous observation, including standalone CLI calls, a ref indexes the current layout only. For separate invocations prefer `harmony-use click-element --text "OK" --exact`.
- On PC, vertical wheel `amount` has no fixed pixel scale. For short ArkWeb steps try `harmony-use key pagedown` or `pageup` in the focused view. For touch-friendly lists try `harmony-use scroll 640 700 --direction down --method swipe --amount 2` (SDK and MCP use `method="swipe"`). This requests a 200-physical-pixel finger movement up. Keep the gesture inside the list. Content travel depends on the app.

## Semantic locators & combined `observe`

v0.4.0 adds lazy `Locator` queries and atomic same-display `observe` with shared semantics across SDK, CLI, and MCP:

| Capability | Python SDK | CLI (`--json`) | MCP Tool |
|---|---|---|---|
| Atomic observation | `device.observe(...)` | `harmony-use observe` | `observe` |
| Query elements | `loc.find(...)` / `loc.count()` | `harmony-use find --locator JSON` | `find_elements` |
| Wait / Assert | `loc.wait_for(...)` / `loc.expect(...)` | `harmony-use wait-for` / `expect` | `wait_for_element` / `expect_element` |
| Verified click | `loc.click(...)` | `harmony-use click-element --locator JSON` | `click_element` (with `locator`) |
| Whole-value fill | `loc.fill(val, mode=...)` | `harmony-use fill --locator JSON` | `fill_element` |
| Bounded scroll | `loc.scroll_into_view(container=...)` | `harmony-use scroll-into-view` | `scroll_into_view` |

```python
from harmony_use import FailureCapture, connect

device = connect()
obs = device.observe(display_id=0, bundle_name="com.example.app", max_elements=150)
scope = dict(display_id=0, bundle_name="com.example.app", window_id=obs.focused_window_ids[0])

btn = device.locator(element_type="Button", text="Continue", **scope)
btn.wait_for(state="present", timeout_s=5.0)
btn.click(timeout_s=5.0)
btn.expect(state="text_equals", value="Done", timeout_s=5.0)

field = device.locator(element_type="TextInput", hint="Search", **scope)
res = field.fill("方案A12", mode="paste", timeout_s=15.0)
if res.requires_user_action:
    raise RuntimeError(f"Stop automation: {res.reason}")
```

- **Error & exit contract**: Semantic domain failures (`ok: false`) preserve structured redacted results — CLI writes JSON to `stdout` and exits `1` (usage/transport errors write to `stderr` and exit `2`), while MCP returns `isError=true` and stays responsive to `ping`.
- **Recovery prompts**: When `requires_user_action` is `true` (`restore_pending` or `human_intervention`), stop automation immediately and do not auto-retry.
- **Opt-in failure capture & cleanup**: Disabled by default. Pass `FailureCapture(directory=..., save_layout=..., save_screenshot=...)` in SDK or `--failure-dir` / `--save-failure-layout` / `--save-failure-screenshot` in CLI (`0o600` files in `0o700` dirs). Default diagnostics, timing traces, and whitelisted `manifest.json` omit query/input values; saved layouts and screenshots may include visible screen text or pixels — delete capture directories after debugging. MCP never accepts host failure-capture paths.
- **`observe` scope & consistency**: `observe` atomically publishes `_last_ui_tree`, `_last_ui_scope`, and `_last_mappers[display_id]` only when pre/post same-display focus and target window checks pass; on mismatch, old refs and mappers remain intact. Note that `observe` consistency checks and optional screenshots inspect the display and may include content outside the requested bundle/window scope. Subsequent actions re-resolve targets rather than reusing stale coordinates.

## More CLI commands

```bash
# Numbered set-of-mark screenshot with compact element legend
harmony-use som --out som.jpeg --max-elements 80

# High-resolution crop in screenshot or physical coordinates
harmony-use zoom 0 0 800 500 --coord-space physical --out zoom.jpeg

# Crop a visible window by id, exact name, or unique substring
harmony-use window-shot browser --out window.jpeg

# Poll for visible display change
harmony-use wait-change --timeout 5 --threshold 0.01 --json

# Pasteboard metadata and key holding
harmony-use clipboard-info --json
harmony-use hold-key shift --duration-ms 500
```

`type` accepts `--mode auto|uitest|paste|paste_restore`; `scroll --direction` accepts `up|down|left|right`.

## Model adapters

The optional protocol adapters in `harmony_use.adapters` map standard computer-use actions to `HarmonyDevice`:

- `AnthropicComputerAdapter` for Anthropic computer-use tool definitions and image blocks
- `OpenAICUAAdapter` for OpenAI `computer_use_preview` tool definitions and screenshot responses

Runnable reference wiring is available in `examples/anthropic_computer_use.py` and `examples/openai_cua.py`. The adapters are part of the zero-required-dependency core; they do not import either vendor SDK.

## Helper app (probes + clipboard)

The optional `helpers/helper_app/` reference project builds a single bundle
(`org.harmonyuse.helper`) with a probe surface, a clipboard writer and a
foreground window for optional clipboard preservation. See the
[helper instructions](helpers/helper_app/README.md) for setup.

**`paste` overwrites the device clipboard and does not restore it.** It writes
the text through the helper and sends Ctrl+V. Use it for ASCII that a Chinese
IME might otherwise convert, or when the target does not accept `uitest` input.

```bash
harmony-use type "huabc123" --mode paste
```

The SDK, CLI and MCP share the same input modes.

| Mode | Behavior |
|---|---|
| `auto` (default) | Uses `uitest` unless a backend was explicitly configured. With a configured backend, every nonempty string uses paste, including plain ASCII. |
| `paste` | Uses the configured backend or looks up the installed `org.harmonyuse.helper/ClipboardAbility` for this call only. If discovery fails, the call raises an error without typing or submitting. |
| `uitest` | Uses the system input tool directly and skips the helper. |
| `paste_restore` | Opens the foreground helper for a single paste and restores one local plain-text record after verifying the edit. Unverified edits require manual restoration. |

**Upgrade the stock helper to 0.2.1+ for ordinary paste**, including configured
`auto`. The client checks a per-request write receipt in `hilog` and fresh local
plain-text metadata from `hidumper`. Older stock helpers ignore the new write
request. Missing confirmation stops the shortcut and Enter, even if the
clipboard has already changed. Custom helper abilities use owner, timestamp
and format checks only, so a missing initial timestamp blocks custom writes.
SDK backends must confirm their own writes or raise.
Ordinary paste cannot verify what the target received. Use `paste_restore`
for verified submission and avoid concurrent copies.

**The system input tool can also overwrite the clipboard.** On the HAD-W32
running OpenHarmony 7.0.0.130, `uitest uiInput inputText` copied Chinese text
to the clipboard even with the helper disabled. This also affects unconfigured
`auto` and the L1 text probes on this build.

Set `HARMONY_CLIPBOARD_HELPER=org.harmonyuse.helper/ClipboardAbility` to opt
into paste for `auto`. A custom `bundle` or `bundle/ability` also works.
Set `HARMONY_CLIPBOARD_HELPER=off` to disable discovery and environment-based
paste. An SDK backend supplied via `HarmonyDevice(..., clipboard=...)` takes
precedence. `HARMONY_USE_HELPER` selects the probe target independently.

### Optional clipboard restoration

On a HarmonyOS PC (API 18+, display 0), install the stock helper 0.2.0 or
later and focus the target window. The mode needs a visible minimize control
and one nonempty local plain-text clipboard record. Unsupported clipboard
formats, an unavailable helper or `off` stop the operation without fallback.

```bash
harmony-use type "huabc123" --mode paste_restore --json
```

Use `device.type_text("huabc123", mode="paste_restore")` in Python or the same
mode in MCP. This opens a window, operates the system PasteButton and switches
focus back to the target. Keep the device idle. Check `detail.clipboard` before
continuing.

- `restored` means the same focused input showed the requested insertion or
  replacement and the helper confirmed the write back. Enter requires
  `submit=true` and a final focus and content check.
- `manual` means the paste shortcut was sent once but the edit could not be
  verified. The SDK returns `ok=false` and `detail.requires_user_action=true`,
  the CLI exits 1, and MCP sets `isError=true` with the same JSON result.
  Stop automation. Check the target, then choose **Restore clipboard** or **Discard
  snapshot** in the helper. Enter is withheld. Omit `submit` for terminals
  and custom controls. HiShell uses Ctrl+Shift+V.

The helper keeps the original record in memory for up to two minutes from
launch. Closing it, process death or expiry can leave temporary text on the
clipboard. The helper skips restoration if it detects another copy. Its
check and write are separate operations. Restoring changes the owner and
timestamp. Typed text may appear in shell history and process arguments. The saved
record is never transmitted to the host.

## Capability probes

OpenHarmony evolves quickly and real hardware behavior diverges from the
documentation — and changes between builds (see
[docs/device-quirks.md](docs/device-quirks.md) for the hardware-verified truth
table). `harmony-use probe` verifies what actually works on the device in
front of you, anchored to a build fingerprint:

```bash
harmony-use probe                          # L0 read-only probes
harmony-use probe --level L1               # + controlled injection against the helper app
harmony-use probe --level L2               # includes L1 input plus deeper checks
harmony-use probe --level L2 --save        # archive the report (~/.cache/harmony-use/probes/)
harmony-use probe --level L2 --diff ~/.cache/harmony-use/probes/probe_<older>.json
harmony-use probe --level L0 --report      # paste-ready markdown for community aggregation
```

`--report` summarizes the model, OS, display, date, package version and verdicts. Review it before sharing. Use `--json` or `--diff` separately for local details. Timing traces also omit commands, target IDs and raw errors.

**L1 and L2 can overwrite the clipboard.** Save important contents first.
Install the [helper](helpers/helper_app/README.md), start with a fresh session
and leave the device idle. Phones and tablets test touch taps, swipes, keys and
ASCII/Chinese text. PC mouse probes are skipped on touch devices. See the
[SGT-AL10 results](docs/capability-matrix.md#phones--tablets) for build-specific evidence.

The workflow: run `--save` before a system update, run `--diff` after it —
the output lists capabilities that were **newly unlocked**, **regressed**, or
otherwise changed across the two builds. Community-sourced results are
aggregated in [docs/capability-matrix.md](docs/capability-matrix.md); please
contribute yours with the probe-report issue template.

## MCP server

Start the server:

```bash
harmony-use-mcp
# or, with safety options:
harmony-use-mcp --hitl-guard --dry-run

# equivalent module/CLI forms:
harmony-use mcp
python3 -m harmony_use.mcp.server --target 127.0.0.1:5555
```

The server is pure standard-library newline-delimited JSON-RPC 2.0 over stdin/stdout. Logs must not be written to stdout by clients embedding the process.

### MCP client configuration

Start with `--dry-run` and call `get_device_info` to check the model. If your client cannot find the command, use the absolute path to `harmony-use-mcp` in your virtual environment. For multiple devices use `"args": ["--dry-run", "--target", "TARGET_ID"]`. Remove `--dry-run` when ready for real input.

```json
{
  "mcpServers": {
    "harmony-use": {
      "command": "harmony-use-mcp",
      "args": ["--dry-run"]
    }
  }
}
```

For multiple devices, run `harmony-use devices --json` first and configure separate named MCP server entries bound with `--target`:

```json
{
  "mcpServers": {
    "harmony-pc": {
      "command": "harmony-use-mcp",
      "args": ["--dry-run", "--target", "PC_TARGET_ID"]
    },
    "harmony-phone": {
      "command": "harmony-use-mcp",
      "args": ["--dry-run", "--target", "PHONE_TARGET_ID"]
    }
  }
}
```

Devin or another agent runtime that supports command-based MCP servers can use the same command. Cherry Studio also accepts this stdio configuration.

If running from a source checkout rather than an installed environment, use a wrapper command that sets `PYTHONPATH` appropriately and selects your Python interpreter.

The MCP entry point accepts `--target`, `--hdc`, `--transport cli|auto|server`, `--server-port`, `--dry-run`, `--allow-blocked-keys`, `--allow-device-admin`, and `--hitl-guard`. Equivalent environment switches are `HARMONY_TRANSPORT=cli|auto|server`, `HARMONY_HDC_SERVER_PORT`, `HARMONY_DRY_RUN=1`, `HARMONY_ALLOW_BLOCKED_KEYS=1`, `HARMONY_ALLOW_DEVICE_ADMIN=1`, and `HARMONY_HITL_GUARD=1`.

### MCP tools

The server exposes **34 tools by default** (and **42 tools** when `--allow-device-admin` / `HARMONY_ALLOW_DEVICE_ADMIN=1` is enabled):
`list_targets`, `select_target`, `find_elements`, `wait_for_element`, `expect_element`, `fill_element`, `scroll_into_view`, `observe` (multi-device & semantic v0.4 tools), alongside the v0.3 observation, input, window, app, and read-only system tools.

All device-scoped tools accept an optional `target` parameter (overriding the session default set via `select_target`, `--target`, or `HARMONY_TARGET`). Per-target `HarmonyDevice` instances isolate `ref`s, coordinate mappers, and HITL baselines, and disconnected targets never fall back or replay onto another online device.

- `list_targets` (optional `include_info=true`)
- `select_target`
- `get_device_info`
- `screenshot`
- `get_ui_tree`
- `click`
- `click_element`
- `mouse_move`
- `drag`
- `scroll`
- `type_text`
- `press_key`
- `list_windows`
- `focus_window`
- `launch_app`
- `stop_app`
- `list_apps`
- `wait`
- `annotated_screenshot`
- `zoom_screenshot`
- `window_screenshot`
- `wait_for_change`
- `resume_hitl`
- `get_top_app`
- `get_app_info`
- `list_port_forwards`
- `get_system_status`
- `get_hilog` (privacy-filtered: requires `tag` or `domain`, max 200 lines)

Gated device-admin tools (exposed and executable only with `--allow-device-admin` / `HARMONY_ALLOW_DEVICE_ADMIN=1`):

- `connect_device`
- `disconnect_device`
- `install_app`
- `uninstall_app`
- `push_file`
- `pull_file`
- `forward_port`
- `remove_port_forward`

Pointer tools default to `coord_space="screenshot"`: coordinates are interpreted in the most recent scaled screenshot and mapped back to physical pixels. If no screenshot has been captured, they fall back to physical coordinates. `click` accepts `button=left|right|middle` and `clicks=1|2|3`; `type_text` accepts the same coordinate-space mapping plus `submit=true` to press Enter after input. `get_ui_tree` defaults to a compact LLM-friendly text format and accepts `format="json"` for the structured representation. `scroll` supports `up`, `down`, `left`, and `right`; horizontal scrolling is implemented as a swipe because Shift+wheel is impossible to express safely on OpenHarmony (see [docs/device-quirks.md](docs/device-quirks.md)). Mouse clicks are injected as hardware-verified paired down/up sequences rather than the unreliable single-command `-M -c` form — the full injection/perception truth table lives in [docs/device-quirks.md](docs/device-quirks.md). `type_text` supports `mode="auto"|"uitest"|"paste"|"paste_restore"`; see [clipboard behavior and configuration](#helper-app-probes--clipboard).

The V0.2 visual tools provide set-of-mark screenshots (`annotated_screenshot`), high-resolution region crops (`zoom_screenshot`), window crops (`window_screenshot`), and screenshot pixel-change polling (`wait_for_change`). These operations preserve offset-aware coordinate mappers so coordinates returned for a crop can still be mapped back to physical display pixels. `resume_hitl` resets the optional human-input baseline.


## Architecture

```text
harmony_use/
├── transport/       # hdc CLI & pure-Python server socket transports, shell_batch, timing trace
├── perception/      # device props, displays, windows, cursor, screenshots, UI trees, vision
├── clipboard/       # pasteboard metadata and optional helper backend
├── adapters/        # Anthropic / OpenAI computer-use protocol adapters
├── actions/         # keycodes, mouse/touch/keyboard input, application control
├── safety/          # blocked-key policy, dry-run, human-input detection
├── device.py        # high-level HarmonyDevice facade and coordinate mapping
├── doctor.py        # read-only setup diagnostics
├── cli.py           # harmony-use command line
└── mcp/server.py    # stdio JSON-RPC MCP server
```

The implementation uses documented or platform-provided HarmonyOS diagnostic/input commands:

- `param get` for device properties
- `hidumper` for display, window, cursor, and input diagnostics
- `snapshot_display` for screenshots
- `uitest dumpLayout` for accessibility trees
- `uinput` for mouse and keyboard injection
- `uitest uiInput` for touch and text input
- `bm` and `aa` for application introspection and lifecycle operations

## Transport modes & timing trace

harmony-use supports both the standard `hdc` CLI transport and a pure-Python stdlib
`HdcServerTransport` that speaks directly to the local `hdc` server over TCP (cutting
per-command subprocess spawn overhead and batching read-only queries with `shell_batch`):

- `--transport cli` (default): spawns the `hdc` executable via subprocess.
- `--transport auto`: probes candidate local `hdc` server ports (including `+10000`
  mapped ports such as `18710` on HarmonyOS PC) for a verified `OHOS HDC` banner; falls
  back to `cli` **only** during connection/handshake (never after a command is sent).
- `--transport server`: strictly uses the local `hdc` server socket and raises
  `TransportError` if unreachable (never spawns a new `hdc` server). In sandboxed
  environments without a working `hdc` CLI binary, start a local TCP `hdc` daemon on
  the host (`hdc -m -s ::ffff:127.0.0.1:8710` or `18710` on HarmonyOS PC) and connect
  targets via `harmony-use --allow-device-admin --transport server connect <ip:port>`.
  (`--server-port` specifies the local HDC server TCP port, not the device `--target` port.)

Configure via CLI/MCP flags (`--transport`, `--server-port`), Python
`connect(..., transport="auto", server_port=...)`, or environment variables
(`HARMONY_TRANSPORT=auto`, `HARMONY_HDC_SERVER_PORT`). `harmony-use doctor`, `harmony-use selftest`
and `harmony-use probe` report the active `transport` and any `fallback_reason`.

### Timing trace (`HARMONY_TRACE=1`)

Set `HARMONY_TRACE=1` to log per-call transport type, operation, exit code, and
elapsed milliseconds to `stderr` (or set `HARMONY_TRACE_FILE=/path/to/trace.log` to
write to a file). Trace output never writes to `stdout`, keeping CLI `--json` and MCP
stdio JSON-RPC streams clean:

```bash
HARMONY_TRACE=1 harmony-use --transport auto selftest --json
```

To verify CLI vs Socket parity, fallback behavior, and unchanged `hdc` server PID on a
real device (wireless or `127.0.0.1` loopback):

```bash
PYTHONPATH=src python3 scripts/diff_test_transport.py --target "$HARMONY_TARGET"
```

## Input boundaries

UTF-8 text entry through `uitest uiInput inputText` works for ArkUI text inputs, including Chinese text in tested scenarios. It may not work in every terminal, Electron, or custom input surface; use the optional clipboard-helper paste mode there. The pure-Python `HdcServerTransport` (`--transport auto|server`) connects to an already-running local `hdc` server without spawning `hdc` per command; `cli` remains the default transport.

## Roadmap

Our goal is to help developers, testers and AI agents complete real tasks reliably through the same Python, CLI and MCP actions. The core stays standard-library only. Socket transport and device management are already available.

| Release | Priorities |
|---|---|
| v0.3.0 · First public release | Verify window focus, improve errors, refresh element positions before clicking, test phone input, simplify setup and publish packages and examples. |
| v0.4.0 · Semantic locators & `observe` | Lazy `Locator`, auto-wait & `expect`, single-dispatch `click`, whole-value verified `fill`, container-scoped `scroll_into_view`, opt-in `FailureCapture`, unified CLI/MCP exit/error contract, and atomic same-display `observe`. |
| v0.5 · Developer tools | Local Inspector, code generation, recording and replay. |
| v0.6 · AI agents | Compact UI updates, error recovery, human intervention and hardware task benchmarks. |

We aim for a first action within five minutes of HDC authorization, at least 95% success on a defined hardware task suite and zero false successes in covered scenarios. These are targets. See the [device matrix](docs/capability-matrix.md) for build-specific evidence.

## Development

Run the offline test suite:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

Tests use mock transports and do not inject input into a real device.

## License

MIT License. See [LICENSE](LICENSE).
