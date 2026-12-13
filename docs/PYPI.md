# harmony-use

Use Python, the command line or a local MCP server to inspect and automate HarmonyOS devices over authorized HDC. The core runs on Python 3.10+ with no required third-party runtime packages. The optional `vision` extra adds Pillow for image annotations, crops and comparisons.

## First capture

Connect one authorized device and check the selected model before saving the screen.

```sh
python -m pip install harmony-use
harmony-use doctor
harmony-use screenshot --out shot.jpeg
```

With multiple devices, specify `--target TARGET_ID` on each command. Start an MCP stdio server with `harmony-use-mcp --dry-run`. This prevents input injection while allowing device observations. Review any screenshots, UI text and device identifiers before sharing them with a client.

[English guide](https://github.com/liz7up/harmony-use#readme) · [中文说明](https://github.com/liz7up/harmony-use/blob/master/README_ZH.md) · [Examples](https://github.com/liz7up/harmony-use/tree/master/examples) · [Device results](https://github.com/liz7up/harmony-use/blob/master/docs/capability-matrix.md) · [Security reports](https://github.com/liz7up/harmony-use/blob/master/SECURITY.md)
