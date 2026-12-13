# Contributing to harmony-use

Bug reports, hardware observations, documentation fixes and small pull requests are welcome in English or Chinese. 欢迎使用中文提交反馈和贡献。

Start with the [roadmap](README.md#roadmap) and [device matrix](docs/capability-matrix.md). For sensitive reports use [SECURITY.md](SECURITY.md).

## Run locally

Use Python 3.10 or newer. A device, vendor SDK and model credentials are unnecessary for the offline suite.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
python -m unittest discover -s tests
python examples/phone_demo.py --dry-run
python -m pip install -e '.[vision]'
python -m unittest discover -s tests
```

The first run exercises the standard library core. Tests that require Pillow should skip. The second run covers vision. CI also runs the [examples](examples/README.md) and checks both distribution archives.

## Prepare your change

- Keep shared behavior in the SDK. Test the affected CLI and MCP surfaces, including unsuccessful outcomes. Preserve newline-delimited JSON on MCP stdout.
- Add a regression test using a synthetic transport. Keep normal tests offline. For an action, distinguish dispatch from observation of the intended result.
- For hardware claims, include model, system build, API, transport, expected and observed changes. Start with `harmony-use doctor --target TARGET_ID` and `harmony-use probe --target TARGET_ID --level L0 --report`. Review the output before sharing.
- Read [device quirks](docs/device-quirks.md) before changing input behavior. L1 and L2 can launch the Helper, inject input and change the clipboard. Use a dedicated test session with disposable data.
- Keep the signed Helper working copy outside this repository. Follow the [Helper guide](helpers/helper_app/README.md) and commit only unsigned source changes.
- Run `git diff --check`, inspect the staged diff for local data and describe tests, hardware limits and compatibility changes in the pull request.
