# Runnable examples · 可运行示例

Install the package from the repository root with `python -m pip install .`. Every script below accepts `--dry-run` and runs completely offline without HDC, Pillow, vendor SDKs, or model keys.

在仓库根目录执行下列命令。所有示例都能用 `--dry-run` 离线运行。前十个示例可用 `--target 设备ID` 读取或预演真机操作（不会注入真实输入）；最后两个适配器示例使用真机时会点击屏幕。

```sh
python examples/phone_demo.py --dry-run
python examples/preview_click.py --dry-run
python examples/fill_and_verify.py --dry-run
python examples/scroll_and_find.py --dry-run
python examples/mcp_roundtrip.py --dry-run
```

| Script | What to look for |
|---|---|
| [phone_demo.py](phone_demo.py) | Screenshot geometry and number of available controls on a phone · 手机只读演示 |
| [map_coordinates.py](map_coordinates.py) | Map the center of a scaled image to physical pixels and back · 坐标转换 |
| [ui_summary.py](ui_summary.py) | Count clickable elements by type without labels · 控件统计 |
| [preview_click.py](preview_click.py) | Locate a target with `Locator` and preview a verified single click · 预演定位点击 |
| [wait_for_text.py](wait_for_text.py) | Auto-wait for an exact label with `Locator.wait_for` · 自动等待指定文字 |
| [fill_and_verify.py](fill_and_verify.py) | Fill a single-line input and verify whole-value echo offline · 离线填入与整值回显 |
| [scroll_and_find.py](scroll_and_find.py) | Scroll a bounded container until a target enters the safe viewport · 限定容器滚动查找 |
| [window_summary.py](window_summary.py) | Count visible and focused windows per display · 窗口统计 |
| [compare_probes.py](compare_probes.py) | Compare two L0 runs in memory, including clipboard metadata checks · 能力对比 |
| [mcp_roundtrip.py](mcp_roundtrip.py) | Initialize MCP, run `observe`, and retrieve device info in process · MCP 组合观察与调用 |
| [anthropic_computer_use.py](anthropic_computer_use.py) | Inspect a tool definition and image blocks · Anthropic 适配器 |
| [openai_cua.py](openai_cua.py) | Inspect a computer action and screenshot result · OpenAI 适配器 |

For live read-only/preview checks, replace `--dry-run` with `--target TARGET_ID` on the first ten scripts. Supply `--text "Continue"` or another exact, non-sensitive label for the preview and wait examples.

**Both adapter examples send a real click at screenshot coordinates (100, 100) when run with `--target`.** Use `--dry-run` unless a disposable test screen is ready.
