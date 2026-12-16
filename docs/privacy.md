# What leaves the device

Use a test account and a screen containing disposable data. Choose a target explicitly if more than one device is connected.

| Operation | Host-visible data | Sharing guidance |
|---|---|---|
| `doctor` | Temporary screenshot and layout, model, display, local tool path and target IDs | The report omits pixels and labels. Remove addresses, IDs and paths before sharing. |
| Screenshots, UI trees and MCP observation | Pixels, labels, app names and window state | Check what your MCP client forwards to its model or stores in logs. Local exports remain until deleted. |
| `probe --level L0 --report` | Model, build, API, display, date, package version and verdicts | Review this Markdown before sharing. L0 reads clipboard metadata. The summary excludes the raw evidence. |
| `probe --save`, `--json`, `--diff` and `selftest` | Local diagnostics can include IDs, paths, errors and observed values | Keep these local. The default probe archive is under `$XDG_CACHE_HOME/harmony-use/probes` or `~/.cache/harmony-use/probes`. |
| `HARMONY_TRACE` and `HARMONY_TRACE_FILE` | Transport, operation, elapsed time, return code and failure or reconnect flags | Version 0.3.0+ omits commands, paths, targets and exception bodies. Earlier logs may contain them. |
| Semantic `FailureCapture` (SDK / CLI `--failure-dir`) | Whitelisted `manifest.json` (`0o600` in `0o700` dir/subdir); optional cached layout JSON and screenshot | Disabled by default (`failure=None`). The redaction guarantee applies to the whitelisted `manifest.json` (which omits query values, input values, targets, and raw exceptions); opt-in layout JSON and screenshots may contain visible page text, field values, and pixels. MCP never accepts host failure-capture paths. |
| Input, paste, L1 and L2 | Typed values may enter command history, process arguments, system logs or the clipboard | Avoid real secrets. Clipboard restoration has [limits](../helpers/helper_app/README.md#foreground-clipboard-preservation-helper-020). Review the [Helper guide](../helpers/helper_app/README.md). |

`--dry-run` on the CLI and MCP still permits real observations. The examples' `--dry-run` mode uses synthetic data. The package does not require a model service. An external agent or client may transmit observations according to its own configuration.

Use [private reporting](../SECURITY.md) for security issues.
