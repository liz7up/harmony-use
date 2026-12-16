# harmony-use

[English](README.md) | [中文](README_ZH.md)

Computer-use toolkit for **HarmonyOS PC, tablet, and phone**. It gives Python programs, CLI users, and MCP-compatible AI agents unified control over real devices using only the **Python 3.10+ standard library** (zero required third-party dependencies; optional `Pillow` `vision` extra for numbered visual grounding and image crops).

> [Download 0.4.1](https://github.com/liz7up/harmony-use/releases/tag/v0.4.1) · [Examples](examples/README.md) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)

## Core features

- **WorkBuddy HarmonyOS Adaptation (Sandbox-ready)**: Built for sandboxed agent clients on HarmonyOS PC (such as WorkBuddy under `uid=20020202`, where CLI `hdc` and `devecocli device|run|log|ui` fail with UDS `ret:-13`).
  - `harmony-use bridge`: Starts or reuses a local TCP HDC server cleanly from HiShell (`--status`, `--port`, `--connect`, `--dry-run`).
  - `harmony-use init workbuddy`: One-shot setup that installs the WorkBuddy Skill (pairing `devecocli` offline `build`/`check`/`signature` with `harmony-use --transport server` live device operations) and atomically merges the compact MCP entry into `~/.workbuddy/mcp.json`.
  - Default `auto` transport: Probes the local TCP HDC server (`8710` / `18710`) first and falls back to `cli` only during connection/handshake (never replaying commands after dispatch).
- **Semantic Locators & Combined `observe`**: Lazy `Locator`, auto-wait & `expect`, single-dispatch verified `click`, whole-value verified `fill`, container-scoped `scroll_into_view`, and atomic same-display `observe` shared across Python SDK, CLI, and MCP.
- **Multi-Surface Perception & Input**: Scaled and full-resolution screenshots, compact accessibility UI trees, window inspection & occluded-window focus (`focus --activate`), mouse/touch/keyboard/UTF-8 text input (plus optional Helper clipboard paste & restore), and optional Pillow visual grounding (`[vision]`).
- **Pure-Stdlib MCP Server & Model Adapters**: Newline-delimited JSON-RPC 2.0 stdio server with `--profile full` (34/42 tools) and `--profile compact` (14/22 core tools), multi-device `list_targets` / `select_target` / per-call `target` isolation, plus built-in `AnthropicComputerAdapter` and `OpenAICUAAdapter`.
- **Fail-Closed Safety & Build Probes**: Blocked high-risk system keys by default, opt-in `--allow-device-admin`, `--dry-run`, `--hitl-guard`, redacted `hilog`/traces, and `harmony-use probe` (`L0`/`L1`/`L2`) for hardware-verified capability checks.

## Installation

### Requirements

1. **Python 3.10+**
2. **OpenHarmony / HarmonyOS `hdc`** on the host (`--hdc`, `HARMONY_HDC_PATH`, `PATH`, or DevEco SDK locations)
3. **Developer mode and HDC authorization** enabled on the target device

### Install from PyPI

```bash
python3 -m venv .venv
source .venv/bin/activate   # Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install harmony-use
# Optional visual grounding (Set-of-Mark annotations, crops, pixel diffs):
python -m pip install "harmony-use[vision]"
```

### Install from source

```bash
git clone https://github.com/liz7up/harmony-use.git
cd harmony-use
python3 -m pip install .
```

### First-run verification

```bash
harmony-use doctor
harmony-use screenshot --out shot.jpeg
```

When multiple devices are connected, pass `--target TARGET_ID` or set `HARMONY_TARGET=TARGET_ID` (run `harmony-use devices --json` to list targets).

### WorkBuddy setup (HarmonyOS PC)

1. In **HiShell** (user domain), start the local TCP HDC bridge once:
   ```bash
   harmony-use bridge
   # Optional: also connect a wireless target (requires --allow-device-admin)
   harmony-use --allow-device-admin bridge --connect <ip:port>
   ```
2. Install the WorkBuddy Skill and compact MCP server configuration (supports `--dry-run` preview and `--server-port`):
   ```bash
   harmony-use init workbuddy
   ```
3. Start a new WorkBuddy session or restart WorkBuddy to load `~/.workbuddy/mcp.json`.

### MCP client setup

Add `harmony-use-mcp` to any stdio MCP client (Claude Code, Cursor, Devin, Cherry Studio, etc.):

```json
{
  "mcpServers": {
    "harmony-use": {
      "command": "harmony-use-mcp",
      "args": ["--profile", "compact", "--dry-run"]
    }
  }
}
```

Remove `--dry-run` when ready for real input. Use `--allow-device-admin` to enable device-management tools (`install_app`, `connect_device`, `push_file`, etc.).

## Documentation & examples

- [12 runnable examples (SDK, MCP, Anthropic/OpenAI adapters)](examples/README.md)
- [Agent skill reference](skill/SKILL.md)
- [Device capability matrix](docs/capability-matrix.md) & [Hardware quirks truth table](docs/device-quirks.md)
- [Privacy & redaction notes](docs/privacy.md)
- [Optional Helper app (probes + clipboard)](helpers/helper_app/README.md)
- [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md)

## License

MIT License. See [LICENSE](LICENSE).
