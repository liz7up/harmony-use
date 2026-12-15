# harmony-use 0.4.0

`harmony-use 0.4.0` adds deterministic semantic locators, auto-wait assertions, whole-value verified input, bounded container scrolling, opt-in local failure capture, and atomic same-display `observe` across SDK, CLI, and MCP.

## Highlights

- **Lazy `Locator` & unpruned `QueryTree`**: Query by `text`, `resource_id`, `element_type`, `description`, `hint`, `clickable`, `scrollable`, and explicit `(display_id, bundle_name, window_id, merge_windows)` scope without mutating `ref`s.
- **Auto-wait, `expect` & deadline propagation**: Shared monotonic deadline across `wait_for`, `expect`, `HdcCliTransport`, and `HdcServerTransport` (including slow-drip socket reads and reconnects).
- **Verified single-dispatch actions**:
  - `Locator.click`: clickable ancestor resolution, clipped hit-point verification, and `windows(include_hidden=True)` occlusion checks on PC and phone.
  - `Locator.fill`: text-independent field anchoring, whole-value echo verification, `Ctrl+A`+`Backspace` clear/replace, and structured `restore_pending` handling in `paste_restore`.
  - `Locator.scroll_into_view`: container-scoped scrolling with stabilization, skip detection, `no_progress`, and `cycle_detected`.
- **Combined `observe` & 34/42 MCP tools (multi-device)**: `device.observe()` / CLI `observe` / MCP `observe` atomically publish `_last_ui_tree`, `_last_ui_scope`, and `_last_mappers[display_id]` only when pre/post same-display focus and target window checks pass. MCP adds `list_targets`, `select_target`, and optional per-call `target` across all device-scoped tools with isolated per-target `HarmonyDevice` state.
- **Dogfood ergonomics & fail-closed safety**: Fail-closed `guard=` enforcement in `actions.apps` / `actions.management`, lazy `HdcServerTransport` target resolution + 3-state `doctor` diagnostics, explicit `UITree.to_compact_text` truncation/multi-window headers + `--max-elements 0` + `--window <name|id>` + `--no-merge-windows`, `focus --activate` occluded-window recovery, `screenshot --path` alias, and honest `type --submit` settle + `submit_verified: false` reporting.
- **Opt-in `FailureCapture` & redaction**: `FailureCapture(directory=..., save_layout=..., save_screenshot=...)` writes `0o600` artifacts with a whitelisted `manifest.json` (`0o700` dirs). Default diagnostics, timing traces, and whitelisted manifests omit query values, input values, targets, and raw exceptions; explicit query/observation results (`find`, `observe`, `get_ui_tree`) and opt-in saved layouts/screenshots may include visible page text, field values, or out-of-scope pixels. MCP never accepts host failure-capture paths.

## Hardware acceptance summary

Verified on **HAD-W32 (PC)** and **SGT-AL10 (phone)** on OpenHarmony 7.0.0.130 (API 26) with Helper 0.2.1 across both HDC `cli` and `server` transports (2026-12-15 batch: 20/20 PC `cli` + 20/20 PC `server` + 20/20 phone `cli` + 20/20 phone `server` = **80/80** inside the Helper 0.2.1 semantic subset; 0 false successes, 0 misclicks, 0 unintended retries, 0 unflagged pending restores). CLI/MCP parity, `--dry-run` zero-writes, PC Chinese IME defense (`huabc123`), PC `paste_restore`, stale-ref/occlusion rejection, and bounded scroll exit all passed on real hardware. See [the capability matrix](capability-matrix.md) for coverage boundaries.
