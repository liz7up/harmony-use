# harmony-use

Use Python, the command line or a local MCP server to inspect and automate HarmonyOS PC, tablet and phone devices over authorized HDC. The core runs on Python 3.10+ with no required third-party runtime packages. The optional `vision` extra adds Pillow for image annotations, crops and comparisons.

## First capture & WorkBuddy HarmonyOS setup

Connect one authorized device and check the selected model before saving the screen (default `--transport auto` probes any running local TCP HDC server before falling back to `cli`):

```sh
python -m pip install harmony-use
harmony-use doctor
harmony-use screenshot --out shot.jpeg
```

For **WorkBuddy on HarmonyOS PC** (where sandboxed shells hit UDS `ret:-13`), run `harmony-use bridge` once in HiShell (user domain), then run `harmony-use init workbuddy` to install the WorkBuddy Skill and compact MCP entry.

With multiple devices, specify `--target TARGET_ID` on each command, or in a single MCP session use `list_targets`, `select_target`, and per-call `target`. Start an MCP stdio server with `harmony-use-mcp --dry-run` (or `--profile compact` for 14/22 core tools). Review any screenshots, UI text and device identifiers before sharing them with a client.

## Semantic locators & `observe`

Use lazy `Locator` queries across Python, CLI, and MCP (`find`, `wait_for`, `expect`, `click`, `fill`, `scroll_into_view`, and atomic same-display `observe`):

```python
from harmony_use import connect

device = connect(target="TARGET_ID")
obs = device.observe(display_id=0, bundle_name="com.example.app", max_elements=150)
scope = dict(display_id=0, bundle_name="com.example.app", window_id=obs.focused_window_ids[0])
btn = device.locator(element_type="Button", text="Continue", **scope)
btn.click(timeout_s=5.0)
btn.expect(state="text_equals", value="Done", timeout_s=5.0)
```

Equivalent CLI flow: `harmony-use observe --bundle com.example.app --json`, `harmony-use click-element --locator '{"element_type":"Button","text":"Continue"}' --json`, and `harmony-use fill --locator ... --value-stdin --mode paste --json`. On domain failure (`ok: false`), CLI prints redacted JSON to `stdout` and exits `1` (`2` for usage/transport errors), while MCP sets `isError=true` and remains responsive to `ping`. If `requires_user_action` is `true` (e.g. `restore_pending` or `human_intervention`), stop automation and do not auto-retry. Opt-in `FailureCapture` (`--failure-dir`) is disabled by default; clean up saved layouts/screenshots after debugging as they may contain visible screen content.

[English guide](https://github.com/liz7up/harmony-use#readme) · [中文说明](https://github.com/liz7up/harmony-use/blob/master/README_ZH.md) · [Examples](https://github.com/liz7up/harmony-use/tree/master/examples) · [Device results](https://github.com/liz7up/harmony-use/blob/master/docs/capability-matrix.md) · [Security reports](https://github.com/liz7up/harmony-use/blob/master/SECURITY.md)
