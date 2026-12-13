# Agent memory — harmony-use

## Product direction (2026-12-13, [roadmap](README.md#roadmap))

- Build reliable HarmonyOS automation for developers, testers and AI agents. Share behavior across SDK, CLI and MCP. Keep the core stdlib-only and extensions optional. Separate command dispatch from evidence of success.
- v0.3.0 public release priorities, in order: focus verification and diagnostics, fresh element resolution, phone L1 and compatibility data, setup diagnostics and first-run flow, then docs, examples, privacy review and distribution. Socket transport and device management already landed.
- HAD-W32 PC and SGT-AL10 phone both passed 8/8 read-only L0 checks on OpenHarmony 7.0.0.130 on 2026-12-13. On the SGT-AL10, fresh Helper 0.2.1 sessions via CLI and server passed 5/5 applicable L1 checks (tap, swipe, key before text, ASCII and Chinese). Four PC mouse checks skipped. Clipboard timestamp changed with owner `testserver`. See `docs/capability-matrix.md`. Do not generalize ASCII results across IMEs.
- v0.4 locators, auto-wait and assertions. v0.5 local Inspector, code generation and replay. v0.6 compact observations, recovery, human intervention and task benchmarks. Defer OCR, model integration and direct hdcd work.
- Goals: first action within five minutes after HDC authorization, ≥95% success on a defined hardware task suite, zero false successes in covered scenarios, PC/phone/tablet evidence and ten runnable examples.

## Verification commands

- First run from a clean environment with `harmony-use doctor --json`. Verify the target and model, then try the suggested screenshot command in a temporary directory. Use `--target` for phone-only runs. Missing Pillow or Helper is nonblocking. Keep diagnostics read-only and omit screenshot data and layout text from reports.
- Full test suite: `PYTHONPATH=src python3 -m unittest discover -s tests` (Python 3.10+, use `python3.13` on Macs with system Python 3.9)
- Without Pillow simulation: block `PIL` import and rerun — vision tests must skip cleanly, not fail
- Examples offline: `PYTHONPATH=src python3 examples/anthropic_computer_use.py --dry-run` (and `openai_cua.py`)
- MCP smoke: run `harmony-use-mcp` and speak JSON-RPC on stdin; hdc child processes must never inherit MCP stdin (O_NONBLOCK EOF bug — fixed via `stdin=subprocess.DEVNULL`, do not regress)

## Device truths (read before touching input injection)

`docs/device-quirks.md` is the hardware-verified truth table — **trust it over Huawei docs**. Highlights verified on HAD-W32 / OpenHarmony-7.0.0.130:

- `uinput -M -c` single-command click: verified no-op on an Oct-2026 build, verified **working** on 7.0.0.130 — build-dependent, never rely on it. Paired `-d/-u` in one invocation works on both (this is why `click` is implemented that way; regression tests pin it).
- Key state is per-uinput-process: key-down in one process cannot be released in another, and unreleased keys wedge system-wide. Never split down/up across hdc invocations (horizontal scroll uses swipe instead of Shift+wheel for this reason).
- `uitest inputText` ASCII is mangled by active Chinese IME composition (`huabc123` → `换成23`, digit `1` selects candidate #1). UTF-8 Chinese round-trips fine. ASCII credentials/URLs/commands must use clipboard paste mode.
- Open question: keyevent focus routing — injected keys did not surface in a focusable pad when a TextInput previously held focus (probe honestly reports `unknown`).
- WMS includes full-screen system layers above apps. Check known app obstructions and verify same-display focus after a single click. In the HAD-W32 helper's ArkUI list on 7.0.0.130, wheel amount 180 moved first row 00→14 and explicit swipe amount 2 moved 14→18 (one run, 2026-12-13). ArkWeb scaling remains uncalibrated.
- A ref belongs to the last layout shown to the caller. Re-read the layout before clicking. Internal observations (including clipboard and probe reads) must use `update_refs=False` to avoid rebinding refs.

## Capability probes

- `harmony-use probe --level L0|L1|L2 [--save] [--diff OLD] [--report]`; archive dir = `$XDG_CACHE_HOME/harmony-use/probes` or `~/.cache/harmony-use/probes` (note: inside the Devin CLI sandbox XDG_CACHE_HOME points into the sandbox domain, so baselines land there).
- Workflow: `--save` before a system update, `--diff` after — lists newly unlocked/regressed capabilities. L1 needs the helper app installed; skips cleanly otherwise.
- When editing probes: verdicts must be evidence-backed yes/no/unknown/skip; never guess delivery from shell exit codes alone.

## Helper app (probe target + clipboard writer)

- Maintain the unsigned scaffold in `helpers/helper_app/`. Keep the signed working copy and signing material outside the repo. Copy changed source files into that working copy before rebuilding. See the [Helper guide](helpers/helper_app/README.md).
- For local machine paths and build commands consult `.harmony-use.local.md` when present. Keep this file untracked.

## Release preparation

- The package version comes from `src/harmony_use/__init__.py`. CLI, MCP and setuptools must agree. The independently signed Helper uses its own version.
- See [release steps](docs/releasing.md). Exercise all ten examples with `--dry-run`. Only the two adapter examples send live input with `--target`.
- Keep trace output limited to timing metadata and use `probe --report` for a reviewed summary. Do not share local raw evidence.
