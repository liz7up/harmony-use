# harmony-use 0.4.1

`harmony-use 0.4.1` makes zero-config setup work out of the box for sandboxed agent clients on HarmonyOS PC (such as WorkBuddy) as well as standard developer shells.

## Highlights

- **WorkBuddy HarmonyOS Adaptation (`harmony-use bridge` + `harmony-use init workbuddy`)**:
  - Run `harmony-use bridge` in HiShell (user domain) to reuse an existing TCP HDC server or start `hdc -m -s 127.0.0.1:<port>` cleanly (`--status`, `--port`, `--connect` gated by `--allow-device-admin`, `--dry-run`).
  - Run `harmony-use init workbuddy` for one-shot setup: installs `~/.workbuddy/skills/harmony-use/SKILL.md` (pairing `devecocli` offline `build`/`check`/`signature` with `harmony-use --transport server`) and atomically merges the compact MCP entry into `~/.workbuddy/mcp.json` (preserving file permissions and forwarding `--server-port`, `--hdc`, and `PYTHONPATH`).
- **Default transport switched to `auto`**: `harmony-use` and `harmony-use-mcp` probe the local TCP HDC server (`8710` / `18710`) first and fall back to `cli` only during connection/handshake (never replaying global commands after dispatch). `doctor` detects sandboxed UDS `-13` environments (without HiShell false positives) and running TCP bridges to give direct recovery steps.
- **MCP `--profile compact|full`**: `--profile compact` exposes 14 core tools (22 with `--allow-device-admin`) to reduce client context token usage while keeping `--profile full` (34 / 42) as the default.
