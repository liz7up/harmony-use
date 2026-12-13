# harmony-use 0.3.0

This first public release brings Python, CLI and MCP automation to HarmonyOS devices through authorized HDC. The core works without Pillow or model SDKs.

## Try it

Install the wheel attached to this release with Python 3.10 or newer. Connect an authorized device and check the model before capturing the screen.

```sh
python -m pip install https://github.com/liz7up/harmony-use/releases/download/v0.3.0/harmony_use-0.3.0-py3-none-any.whl
harmony-use doctor
```

With multiple devices, add `--target TARGET_ID` to each command. For MCP start with `harmony-use-mcp --dry-run` and call `get_device_info`.

## What changed

- `doctor` checks the setup and offers a next step. Window focus now requires a same-display observation. Element clicks recheck the original layout scope.
- Ten offline examples cover observation, coordinate conversion, click previews, MCP and two model adapters.
- Timing traces and community reports omit raw commands and diagnostic evidence. Local reports and screenshots still need review before sharing.

## Hardware coverage

On the SGT-AL10 running OpenHarmony 7.0.0.130, the phone passed eight read-only probes. Earlier controlled Helper runs passed five applicable input checks. Keyboard and application behavior vary by build. Tablet input and ArkWeb scroll scaling need further measurements. The optional Helper remains at 0.2.1 and must be signed locally.

[中文指南](https://github.com/liz7up/harmony-use/blob/v0.3.0/README_ZH.md) · [Examples](https://github.com/liz7up/harmony-use/tree/v0.3.0/examples) · [Device matrix](https://github.com/liz7up/harmony-use/blob/v0.3.0/docs/capability-matrix.md)
