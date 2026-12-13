# Changelog

## 0.3.0 · Unreleased

The first planned public release targets Python 3.10+ and keeps Pillow optional.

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
