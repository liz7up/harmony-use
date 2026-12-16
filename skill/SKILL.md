---
name: harmony-use
description: Control and inspect HarmonyOS PC, tablet, or phone through hdc using screenshots, accessibility trees, windows, mouse, touch, keyboard, text, and app lifecycle actions. Use when asked to operate or observe a HarmonyOS device from an AI agent.
---

# harmony-use Agent Skill

Use this skill when a task requires observing or controlling a HarmonyOS PC, tablet, or phone.

## Safety rules

1. Prefer read-only inspection first: `doctor`, `selftest`, `info`, `windows`, `ui-tree`, `screenshot`.
2. Never use blocked system keys unless the user explicitly authorizes it and `--allow-blocked-keys` is set.
3. Use `--dry-run` when validating exact commands before real input.
4. Enable `--hitl-guard` for collaborative desktop sessions so human input pauses automation.
5. Do not install software, transfer files, forward ports, or change device connections unless the user explicitly requests it and `--allow-device-admin` (or `HARMONY_ALLOW_DEVICE_ADMIN=1`) is enabled.
6. Use screenshot coordinates through MCP pointer tools or Python `coord_space="screenshot"` whenever possible.

## Setup check

Run `harmony-use doctor --json` and check `ok`, `checks` and `next_steps`. When a specific device is requested, pass `--target` or set `HARMONY_TARGET` before diagnostics. Otherwise a unique loopback target takes priority among multiple devices. Confirm the reported model before any input. Missing Pillow or Helper only affects optional features. For deeper read-only checks, run `harmony-use selftest --json` on the same target.

## Recommended workflow

1. Capture device state:
   - `harmony-use info --json`
   - `harmony-use windows --json`
   - `harmony-use screenshot --out shot.jpeg`
   - `harmony-use ui-tree --max-elements 80`
2. Locate the target window or UI element.
3. Prefer semantic actions (`click_element`, `focus_window`) over raw coordinates when the accessibility tree exposes them.
4. For coordinate actions, calculate positions relative to the scaled screenshot; MCP tools default to that coordinate space.
5. After each action, capture a fresh screenshot or UI tree before deciding the next step.
6. Keep actions small and reversible.

## Python pattern

```python
from harmony_use import connect

device = connect()
shot = device.screenshot(max_width=1280)
tree = device.ui_tree(max_elements=200)

matches = tree.find(text="OK", clickable=True)
if matches:
    device.click_element(ref=matches[0].ref)
else:
    device.click(640, 426, coord_space="screenshot")
```

## CLI quick reference

- `harmony-use devices --json`
- `harmony-use info --json`
- `harmony-use screenshot --out shot.jpeg` (alias `--path`; downscaled to `--max-width 1280` unless `--full-res`; `click`/`tap`/`ui-tree` use physical display pixels)
- `harmony-use ui-tree --max-elements 80` (`--max-elements 0` for unlimited; `--window <id|name>`; `--no-merge-windows`)
- `harmony-use focus <window> [--activate]` (use `--activate` to launch/raise occluded windows)
- `harmony-use windows --json`
- `harmony-use click X Y [--button left|right|middle] [--clicks 1|2|3]`
- `harmony-use find --locator JSON [--limit 20] --json`
- `harmony-use wait-for --locator JSON [--state present] [--value VAL] [--timeout 5] --json`
- `harmony-use expect --locator JSON [--state present] [--value VAL] [--timeout 5] --json`
- `harmony-use click-element (--ref REF | --text TEXT [--exact] | --locator JSON [--timeout 5])`
- `harmony-use fill --locator JSON (--value STR | --value-stdin) [--mode auto|uitest|paste|paste_restore] --json`
- `harmony-use scroll-into-view --locator JSON --container JSON [--direction down|up] [--method auto|wheel|swipe] --json`
- `harmony-use observe [--bundle B] [--window W] [--include-screenshot --out shot.jpeg] --json`
- `harmony-use probe [--level L0|L1|L2] [--save] [--diff OLD_JSON] [--report]`

## Capability probes

Device capabilities change across OpenHarmony builds; never assume documentation matches hardware (read the repo's `docs/device-quirks.md` truth table before adding injection paths). Use `harmony-use probe` to verify what works on the current device: L0 is read-only and always safe, L1 injects input only into the optional helper app (`helpers/helper_app`, bundle `org.harmonyuse.helper`, skips cleanly when absent), L2 adds deeper side-effect-free behavioral probes. Workflow: `--save` before a system update, `--diff` after it to list newly unlocked/regressed capabilities.

## MCP tools

When harmony-use is exposed as an MCP server, start it with `harmony-use-mcp` and optionally `--transport cli|auto|server`, `--server-port`, `--profile full|compact`, `--hitl-guard`, `--dry-run`, `--allow-device-admin`, `--target`, or `--hdc`; environment variables `HARMONY_TRANSPORT`, `HARMONY_HDC_SERVER_PORT`, `HARMONY_MCP_PROFILE=full|compact`, `HARMONY_HITL_GUARD=1`, `HARMONY_DRY_RUN=1`, `HARMONY_ALLOW_DEVICE_ADMIN=1`, and `HARMONY_TRACE=1` are also honored. Default tools (34): `list_targets`, `select_target`, `get_device_info`, `screenshot`, `get_ui_tree`, `click`, `click_element`, `mouse_move`, `drag`, `scroll`, `type_text`, `press_key`, `list_windows`, `focus_window`, `launch_app`, `stop_app`, `list_apps`, `wait`, `annotated_screenshot`, `zoom_screenshot`, `window_screenshot`, `wait_for_change`, `resume_hitl`, `get_top_app`, `get_app_info`, `list_port_forwards`, `get_system_status`, `get_hilog` (requires `tag` or `domain`, max 200 lines), `find_elements`, `wait_for_element`, `expect_element`, `fill_element`, `scroll_into_view`, `observe`. Device-scoped tools accept optional `target` (isolating refs, mappers, and HITL baselines per device). Gated admin tools (+8, 42 total when `--allow-device-admin` / `HARMONY_ALLOW_DEVICE_ADMIN=1` is set): `connect_device`, `disconnect_device`, `install_app`, `uninstall_app`, `push_file`, `pull_file`, `forward_port`, `remove_port_forward`. Low-level `harmony_use.actions.apps` / `harmony_use.actions.management` admin functions also enforce `guard=` fail-closed.

Always call `screenshot` before coordinate-based clicking when visual grounding is required. The returned metadata includes logical and physical dimensions plus the coordinate mapper. `get_ui_tree` defaults to compact text; use JSON format only when structured fields are necessary. `click` supports button names and click counts, and `type_text` supports screenshot-coordinate mapping plus `submit`.


## V0.2 additions

- Optional visual grounding requires `pip install 'harmony-use[vision]'`; core automation remains stdlib-only.
- Prefer `annotated_screenshot`/`harmony-use som` when the model needs numbered visual element references.
- Use `zoom_screenshot` or `window_screenshot` for high-resolution region inspection without losing offset-aware coordinate mapping.
- Use `wait_for_change` after an action instead of fixed sleeps when visual feedback is expected.
- Explicit `paste` discovers the installed clipboard helper (0.2.1+ with `hilog` and `hidumper` access) for one call and overwrites the clipboard without restoring it. Unconfigured `auto` uses `uitest`. Setting `HARMONY_CLIPBOARD_HELPER=bundle/ability` opts all nonempty `auto` input into paste. Set it to `off` to disable discovery and environment-based paste. System `uitest inputText` can still overwrite the clipboard with Chinese input on some builds.
- For explicit clipboard preservation on a PC, use `paste_restore` with the stock helper 0.2.0+ and a single local plain-text record. This changes focus. On `detail.clipboard=manual`, the tool reports `ok=false`, `detail.requires_user_action=true` (CLI exit 1, MCP `isError=true`). Stop automation, check the target and use **Restore clipboard** within two minutes. Do not repeat the paste or submit automatically.
- MCP exposes 34 tools by default (42 with `--allow-device-admin`), including `list_targets`, `select_target`, per-call `target`, `find_elements`, `wait_for_element`, `expect_element`, `fill_element`, `scroll_into_view`, `observe`, `annotated_screenshot`, `zoom_screenshot`, `window_screenshot`, `wait_for_change`, `resume_hitl`, and read-only device management tools.

## Transport & tracing

- Default transport is `auto` (probes local TCP HDC server first and falls back to `cli` only pre-dispatch). Pass `--transport server` for strict socket mode in sandboxed clients (pair with `harmony-use bridge` in HiShell and `harmony-use init workbuddy`); pass `--transport cli` to force subprocess `hdc`. Optional `--server-port` / `HARMONY_HDC_SERVER_PORT` overrides discovery.
- MCP supports `--profile full` (34/42 tools, default) and `--profile compact` (14/22 core tools, `HARMONY_MCP_PROFILE=compact`) to reduce context token usage.
- Check `selftest --json` (`transport` and optional `fallback_reason`) to confirm which transport is active.
- Set `HARMONY_TRACE=1` (or `HARMONY_TRACE_FILE=/path/to/log`) to inspect per-call transport latency; traces write to `stderr` or the trace file and never pollute `stdout` or MCP JSON-RPC streams.
