# Changelog

## 0.4.1 · 2026-12-16

Sandboxed agent onboarding (`bridge`, `init workbuddy`), default `auto` transport, and compact MCP tool profile.

### Added

- `harmony-use bridge [--port PORT] [--connect ADDR ...] [--status] [--dry-run] [--json]` to inspect or start the local TCP HDC server from HiShell / user-domain shells without disturbing an already-healthy server (`--connect` requires `--allow-device-admin`; `--status` does not).
- `harmony-use init workbuddy [--mode both|skill|mcp] [--transport server|auto|cli] [--profile compact|full]` to install the WorkBuddy skill (`devecocli` build + `harmony-use` device workflow) and atomically merge `harmony-use` into `~/.workbuddy/mcp.json` (preserving file permissions and forwarding `--server-port` / `--hdc` / `PYTHONPATH`).
- MCP `--profile compact|full` (`HARMONY_MCP_PROFILE`) exposing 14/22 core tools in `compact` mode or 34/42 in `full` mode.

### Changed & Fixed

- `DEFAULT_TRANSPORT_MODE` flipped from `cli` to `auto`; `auto` falls back to `cli` only during connection/handshake and never replays global server commands after dispatch (including `list_targets` `[Fail]` responses).
- `doctor` detects sandboxed UDS `-13` environments (excluding HiShell `hishell_hap` / `CLAUDE_SESSION_ID` false positives) and running TCP bridges to surface direct `harmony-use bridge` next steps.

## 0.4.0 · 2026-12-15

Semantic locators, auto-wait assertions, whole-value verified input, bounded container scrolling, opt-in failure capture, and atomic same-display `observe`.

### Added

- Lazy, immutable `Locator` / `LocatorSpec` backed by an unpruned `QueryTree` preserving ancestor chains, disabled nodes, `displayId`, `accessibilityId`, `hashcode`, `hierarchy`, and `clip` attributes without mutating caller refs.
- Auto-wait & retryable assertions (`wait_for` / `expect`) with shared monotonic `Deadline` propagation across both CLI and Server transports, including `timeout_s=0` single-shot bounded observation.
- Pre-verified single-dispatch `Locator.click` with same-window clickable ancestor resolution, clipped hit-point validation, and `windows(include_hidden=True)` occlusion checks on both PC and phone.
- `Locator.fill` with text-independent field anchoring, whole-value echo polling, non-empty `Ctrl+A`+`Backspace` clear/replace, and structured `restore_pending` state in `paste_restore`.
- Container-scoped `Locator.scroll_into_view` with nearest-scrollable-ancestor ownership, layout stabilization, skip detection (`coverage_unknown`), `no_progress`, and `cycle_detected`.
- Opt-in local `FailureCapture` (`0o700` dir, `0o600` files, whitelisted `manifest.json`, zero extra `dumpLayout` calls) and `uitest uiInput text` redaction.
- Unified CLI (`find`, `wait-for`, `expect`, `click-element --locator`, `fill`, `scroll-into-view`, `observe`) and MCP tools (34 regular / 42 admin) with atomic same-display `observe` ref/mapper publishing, multi-device `list_targets` / `select_target`, and optional per-call `target` isolation.
- Opt-in `focus --activate` (and MCP `focus_window(activate=true)`) occluded-window recovery via `/proc/<pid>/cmdline` bundle lookup, `ui-tree --window <name|id>` / `--max-elements 0` / `--no-merge-windows`, `screenshot --path` alias, and lazy `HdcServerTransport` target resolution with 3-state `doctor` server diagnostics.
- Offline scripted-memory examples `fill_and_verify.py` and `scroll_and_find.py`.

### Fixed

- `UITree.to_compact_text(None)` no longer raises `TypeError`; `UITree.to_compact_text` now surfaces explicit truncation headers/footers and multi-window group headers.
- `actions.apps` and `actions.management` admin functions now enforce `guard=` fail-closed (`BlockedActionError` when disabled).
- `device.type_text(..., submit=True)` now waits briefly for paste/input settle before Enter and reports `submit_dispatched` / `submit_verified: False` honestly instead of implying verified navigation.
- `CommandExecutionError.diagnostic()` now redacts coordinate-free `uitest uiInput text` payloads.

## 0.3.0 · 2026-12-13

The first public release targets Python 3.10+ and keeps Pillow optional.

### Added

- Read-only `harmony-use doctor` with machine-readable checks, target selection help and a suggested first screenshot command.
- `--version` for both entry points, plus ten offline examples covering the SDK, MCP and adapter workflows.
- Touch, swipe, key and text probe coverage for phones, with results tied to the tested SGT-AL10 build.
- Page Up and Page Down aliases and an explicit swipe option for scrolling.

### Fixed

- Window focus requests check known obstructions and verify focus on the same display.
- Element clicks refresh the original layout scope. Missing or ambiguous matches stop the action.
- MCP identifies missing tool arguments. Command errors bound diagnostic output and suppress sensitive input details.

### Compatibility and privacy

- Timing traces omit target IDs, commands, paths and exception text. `probe --report` prints a summary without raw evidence. Run `--json` or `--diff` separately for local analysis.
- Adapter examples require an explicit choice of `--dry-run` or a live `--target`.
- CLI remains the default transport. The optional Helper retains its independent version 0.2.1. Input behavior varies by build, application and keyboard. See the [matrix](docs/capability-matrix.md).
