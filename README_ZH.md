# harmony-use

[English](README.md) | [中文](README_ZH.md)

面向 **HarmonyOS PC、平板和手机** 的 Computer Use 工具包。它为 Python 程序、命令行用户以及兼容 MCP 的 AI Agent 提供结构化能力：

- 设备与屏幕信息
- 窗口和鼠标指针状态
- 缩放截图
- 无障碍 UI 树
- 鼠标、触摸、键盘与文本输入
- 应用启动和停止

本项目基于 OpenHarmony/HarmonyOS 自带开发者工具实现，**核心包与 MCP 服务器只依赖 Python 3.10+ 标准库**，没有必需的第三方 Python 运行时依赖。Pillow 是可选 `vision` 扩展，只用于视觉标号、裁剪和图像差异，不是必需项。

> [下载 0.4.0](https://github.com/liz7up/harmony-use/releases/tag/v0.4.0)。查看[安装说明](#安装)、[12 个示例](examples/README.md)、[更新记录](CHANGELOG.md)、[贡献指南](CONTRIBUTING.md)和[安全反馈](SECURITY.md)。

## 手机真机演示

安装后，将 `HARMONY_TARGET` 设为手机的 HDC 目标 ID。以下是 2026-12-13 的实测输出。脚本检查 JPEG 并统计控件数量，不保存图片或打印界面文字。

```console
$ python examples/phone_demo.py --target "$HARMONY_TARGET"
SGT-AL10 | OpenHarmony-7.0.0.130 | API 26
Display 1320x2848 | preview 320x690
UI elements 50 (limit 50) | clickable 13
Live read-only capture
```

控件数量随页面变化。没有设备时，用 `python examples/phone_demo.py --dry-run` 离线试跑，或用 `python examples/mcp_roundtrip.py --dry-run` 体验本地 MCP 调用。分享记录前请阅读[隐私说明](docs/privacy.md)。

## 安全设计

自动化会真实控制桌面，因此项目内置：

- 默认屏蔽高风险按键：Meta/Super/Win、右 Meta、电源键、睡眠键
- 默认关闭高权限设备管理动作（`connect`、`disconnect`、`install`、`uninstall`、`push`、`pull`、`fport`、`fport-rm`），需显式启用 `--allow-device-admin`、`HARMONY_ALLOW_DEVICE_ADMIN=1` 或 `SafetyConfig(allow_device_admin=True)`
- `hilog` 日志查询内置隐私过滤（必须提供非空 `tag` 或 `domain`，最多返回 200 行）
- `--dry-run`：只验证命令构造，不注入输入
- 可选 `--hitl-guard`：检测自动操作之后是否出现人工输入
- 通过 `shlex.join` 严格序列化远端 shell 参数
- 支持物理像素、截图逻辑像素、0–1000 归一化坐标

开启被屏蔽按键或无人值守自动化前，请务必确认 Agent 行为边界。

## 环境要求

1. Python 3.10 或更高版本。
2. 主机上安装 OpenHarmony/HarmonyOS `hdc` 工具。
3. 目标设备开启开发者模式并完成 HDC 授权。

传输层按以下顺序查找 `hdc`：显式参数、`HARMONY_HDC_PATH`/`HDC_PATH`、`HDC_HOME`、`PATH`、DevEco 标准目录，以及用户目录中的常见便携工具目录。

## 安装

连接一台已授权的设备，在 macOS 或 Linux 终端运行以下命令。Windows PowerShell 用户可用 `py -m venv .venv` 创建环境，再用 `.venv\Scripts\Activate.ps1` 激活。

```bash
git clone https://github.com/liz7up/harmony-use.git
cd harmony-use
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
harmony-use doctor
```

使用 uv 时，也可在仓库根目录运行 `uvx --from . harmony-use doctor`。用 `harmony-use --version` 和 `harmony-use-mcp --version` 核对版本。

看到 **Ready for read-only capture** 后，核对设备型号，复制报告末尾带有目标 ID 的截图命令。图片会保存到当前目录的 `shot.jpeg`。只连接一台设备时，也可以直接运行 `harmony-use screenshot --out shot.jpeg`。

### 首次使用排查

- **找不到设备**。运行 `hdc list targets -v`，解锁设备并确认调试授权。找不到 HDC 时，将 `HARMONY_HDC_PATH` 设为可执行文件路径。
- **连接了多台设备**。先用 `harmony-use devices --json` 查看目标，再用 `harmony-use doctor --target 目标ID` 指定设备。用 `export HARMONY_TARGET=目标ID` 可让后续命令沿用该设备。多个目标中若只有一个回环地址（`127.0.0.1:*`），默认优先选择它。本机 PC 与手机同时在线时，操作手机请显式指定手机 ID。
- **可选功能告警**。缺少 Pillow 或 Helper 不影响普通截图。需要标注、裁剪或图像对比时，运行 `python -m pip install ".[vision]"`。诊断只检查 [Helper](helpers/helper_app/) 是否安装，验证输入效果需单独运行 L1 探针。
- **接入 MCP**。按 [stdio 配置说明](#mcp-服务器) 启动服务，调用 `get_device_info` 核对设备型号。

`doctor` 会验证 shell 回显，临时采集缩略截图和无障碍布局。它不会注入输入或读写剪贴板。报告不包含截图和界面文字，分享前请隐去本机路径、设备 ID 和地址。

`harmony-use doctor --json` 输出 `ok`、各项检查结果和 `next_steps`。退出码 0 表示没有阻塞项，1 表示需要处理环境问题，2 表示命令行参数有误。

开发时可用 `python -m pip install -e .`，或直接运行 `PYTHONPATH=src python3 -m harmony_use doctor`。已备齐构建工具的离线环境可用 `python -m pip install --no-build-isolation --no-deps -e .`。

## 只读自检

需要进一步检查时，运行 `harmony-use selftest --json`。

自检项目包括目标发现、设备属性、屏幕、窗口、指针、输入时间戳、缩放临时截图和无障碍布局捕获。设备上的临时文件会被清理，不执行任何输入注入或应用启动。

## CLI 示例

```bash
harmony-use devices --json
harmony-use info --json
harmony-use screenshot --out shot.jpeg --max-width 1280   # 默认缩放到 1280px 宽（--path 与 --out 等价）
harmony-use ui-tree --max-elements 80                       # --max-elements 0 表示不截断
harmony-use ui-tree --window browser0 --no-merge-windows    # --window 支持窗口 ID 或名称
harmony-use ui-tree --json --raw-out raw-layout.json
harmony-use screenshot --out full.jpeg --full-res
harmony-use windows --json
harmony-use windows --all --json
harmony-use focus --json

# 干跑，不注入输入
harmony-use --dry-run click 640 400 --button right --clicks 2 --json

# 鼠标
harmony-use hover 640 400
harmony-use drag 100 100 600 600 --duration-ms 700
harmony-use scroll 640 400 --direction up --amount 5

# 触摸（平板/手机常用）
harmony-use tap 500 900
harmony-use swipe 500 1200 500 300 --velocity 800

# 键盘
harmony-use key ctrl+shift+p
harmony-use key shift tab
harmony-use key enter
harmony-use keys --json

# UTF-8 文本；换行会拆分为 Enter
harmony-use type "hello world"
harmony-use type --at 500 300 --submit "第一行
第二行"

# 应用
harmony-use apps --keyword settings
harmony-use launch com.example.app --ability com.example.app.MainAbility
harmony-use stop com.example.app

# 按窗口 ID 或名称聚焦（被遮挡时可加 --activate 解析包名并拉起窗口）
harmony-use focus 72
harmony-use focus browser0 --activate

# 只读设备诊断与查询
harmony-use top-app
harmony-use app-info com.example.app
harmony-use status
harmony-use fport-ls --json
harmony-use hilog --tag MyApp --level E --lines 100

# 受控设备管理命令（需启用 --allow-device-admin 或 HARMONY_ALLOW_DEVICE_ADMIN=1）
harmony-use --allow-device-admin connect 192.0.2.10:5555
harmony-use --allow-device-admin disconnect 192.0.2.10:5555
harmony-use --allow-device-admin install entry.hap
harmony-use --allow-device-admin uninstall com.example.app
harmony-use --allow-device-admin push local.txt /data/local/tmp/local.txt
harmony-use --allow-device-admin pull /data/local/tmp/local.txt ./out.txt
harmony-use --allow-device-admin fport tcp:8080 tcp:8080
harmony-use --allow-device-admin fport tcp:8080 tcp:8080 --reverse
harmony-use --allow-device-admin fport-rm tcp:8080 tcp:8080
```

全局参数包括 `--target`、`--display`、`--hdc`、`--transport cli|auto|server`、`--server-port`、`--json`、`--dry-run`、`--allow-blocked-keys`、`--allow-device-admin` 和 `--hitl-guard`。

## Python SDK 示例

```python
from harmony_use import connect, SafetyConfig

device = connect(safety=SafetyConfig(hitl_guard=True))  # 可选：transport="auto"
print(device.info().to_dict())

shot = device.screenshot(max_width=1280, save_path="screen.jpeg")
print(shot.width, shot.height, shot.mapper.to_dict())

# 使用缩放截图上的坐标，自动映射回物理像素
device.click(640, 426, coord_space="screenshot")

tree = device.ui_tree(max_elements=200)
print(tree.to_compact_text())
device.click_element(text="确定")

device.press_key("ctrl+shift+p")
device.type_text("第一行\n第二行")
```

坐标空间：

- `physical`（SDK/CLI 默认）：显示屏本地物理像素
- `screenshot` / `logical`（MCP 指针工具默认）：最近一次缩放截图中的像素
- `normalized`：每个坐标轴 0–1000

### 窗口聚焦、元素点击与滚动

- `focus_window` 先检查标题栏点击点是否被其他应用窗口遮挡，最多点击一次，再核对目标屏幕的焦点。发现遮挡或无法确认焦点时抛出 `WindowFocusError`，CLI 非零退出，MCP 返回 `isError=true`。若需自动拉起被遮挡窗口，可显式传入 `--activate`（CLI `focus <window> --activate`，MCP `activate=true`），从 `/proc/<pid>/cmdline` 解析包名后启动并验证焦点。干跑中的模拟点击会标记 `verified=false`。
- `type --submit` 会在输入/粘贴后短暂等待并尽力发送 Enter，但**不验证**页面导航或提交是否生效（返回 `submit_verified: false`）；需要确认生效请使用 `Locator.fill` 配合 `expect` / `wait-change`。
- 底层 `harmony_use.actions.apps` 与 `harmony_use.actions.management` 的管理函数（`install_app`、`uninstall_app`、`connect_wireless`、`disconnect_wireless`、`push_file`、`pull_file`、`forward_port`、`remove_port_forward`）默认 fail-closed 校验 `guard=`，未显式传入 `SafetyConfig(allow_device_admin=True)` 或已启用的 `SafetyGuard` 时会抛出 `BlockedActionError`。
- `click_element` 每次点击前重新读取布局。文本和编号二选一。文本优先匹配唯一可点击项。使用最近一次 UI 树或标号截图中的编号时，会按窗口、应用、控件类型、ID 和标签重新定位。元素消失、身份变化或无法唯一识别时请重新观察界面。布局仍可能在读取和点击之间变化。
- 同一 SDK 或 MCP 会话沿用最近观察的屏幕和查询条件。没有历史快照时，编号只表示当前布局中的序号。CLI 各次调用相互独立，跨命令操作建议使用 `harmony-use click-element --text "确定" --exact`。
- PC 纵向滚轮的 `amount` 没有固定像素比例。ArkWeb 滚动过小时，可在目标区域聚焦后使用 `harmony-use key pagedown` 或 `pageup`。支持触摸的列表可用 `harmony-use scroll 640 700 --direction down --method swipe --amount 2`，SDK 和 MCP 使用 `method="swipe"`。该示例请求手指向上移动 200 个物理像素，请确保路径在列表内。内容实际移动距离由应用决定。

## 语义定位与同屏组合观察（`observe`）

v0.4.0 在 SDK、CLI 与 MCP 三端提供同一套惰性 `Locator` 查询与原子化 `observe` 能力：

| 能力 | Python SDK | CLI（`--json`） | MCP 工具 |
|---|---|---|---|
| 同屏组合观察 | `device.observe(...)` | `harmony-use observe` | `observe` |
| 查询控件 | `loc.find(...)` / `loc.count()` | `harmony-use find --locator JSON` | `find_elements` |
| 等待与断言 | `loc.wait_for(...)` / `loc.expect(...)` | `harmony-use wait-for` / `expect` | `wait_for_element` / `expect_element` |
| 核验点击 | `loc.click(...)` | `harmony-use click-element --locator JSON` | `click_element`（支持 `locator`） |
| 整值填入 | `loc.fill(val, mode=...)` | `harmony-use fill --locator JSON` | `fill_element` |
| 限定滚动查找 | `loc.scroll_into_view(container=...)` | `harmony-use scroll-into-view` | `scroll_into_view` |

```python
from harmony_use import connect

device = connect()
obs = device.observe(display_id=0, bundle_name="com.example.app", max_elements=150)
scope = dict(display_id=0, bundle_name="com.example.app", window_id=obs.focused_window_ids[0])

btn = device.locator(element_type="Button", text="继续", **scope)
btn.wait_for(state="present", timeout_s=5.0)
btn.click(timeout_s=5.0)
btn.expect(state="text_equals", value="完成", timeout_s=5.0)

field = device.locator(element_type="TextInput", hint="搜索", **scope)
res = field.fill("方案A12", mode="paste", timeout_s=15.0)
if res.requires_user_action:
    raise RuntimeError(f"请停止自动化并人工处理: {res.reason}")
```

- **错误与退出码契约**：语义领域失败（`ok: false`）保留脱敏结构化结果——CLI 将 JSON 输出到 `stdout` 并退出 `1`（参数或传输错误写 `stderr` 并退出 `2`）；MCP 返回 `isError=true`，且失败后仍可正常响应 `ping`。
- **人工恢复提示**：当 `requires_user_action` 为 `true`（如 `restore_pending` 或 `human_intervention`）时，必须立即停止自动化，不得自动重试。
- **按需失败现场与清理**：默认关闭。仅在 SDK 传入 `FailureCapture(...)` 或 CLI 显式指定 `--failure-dir` / `--save-failure-layout` / `--save-failure-screenshot` 时落盘（`0o700` 目录、`0o600` 文件）。默认诊断、耗时追踪与白名单 `manifest.json` 不含查询值或输入文本；主动保存的布局与截图可能包含可见界面文字或像素，调试后请及时清理。MCP 禁止指定主机落盘路径。
- **`observe` 范围与一致性**：仅当同屏前置/后置焦点与目标窗口校验一致时，才原子发布 `_last_ui_tree`、`_last_ui_scope` 与 `_last_mappers[display_id]`；校验失败或切窗时保留旧引用与坐标映射。注意一致性检查与附图可能包含目标范围之外的同屏内容，后续动作仍会按定位条件重新解析目标。

## 更多 CLI 命令

- Pillow 是可选 `vision` 扩展，核心包和 MCP 服务器仍零必需第三方依赖。
- 新增带编号的 SoM 截图：`harmony-use som --out som.jpeg`。
- 新增高分辨率区域截图：`harmony-use zoom x y width height --out zoom.jpeg`。
- 新增窗口截图：`harmony-use window-shot browser --out window.jpeg`。
- 新增屏幕变化等待：`harmony-use wait-change --timeout 5 --json`。
- 新增剪贴板元数据：`harmony-use clipboard-info --json`。
- 新增按键保持：`harmony-use hold-key shift --duration-ms 500`。
- `scroll --direction` 支持 `up|down|left|right`；横向滚动以 swipe 实现（OpenHarmony 上 Shift+滚轮无法安全表达，跨进程键状态会把修饰键卡死，详见 [docs/device-quirks.md](docs/device-quirks.md)）。鼠标点击一律使用真机验证过的同调用配对 down/up 序列，而非不可靠的 `-M -c` 单命令。
- `type --mode auto|uitest|paste|paste_restore` 支持可选剪贴板粘贴路径，适合终端、Electron 或自定义输入框。
- MCP 支持 `annotated_screenshot`、`zoom_screenshot`、`window_screenshot`、`wait_for_change`、`resume_hitl`。
- 新增 `AnthropicComputerAdapter` 与 `OpenAICUAAdapter`，示例见 `examples/`。
- [可选 Helper 工程](helpers/helper_app/README.md) 提供探针靶场 `EntryAbility`、剪贴板写入组件 `ClipboardAbility` 和前台恢复窗口 `PreserveAbility`。

## 剪贴板粘贴

**`paste` 会覆盖设备剪贴板，原内容不会自动恢复。** 中文输入法可能改写 ASCII 字母，终端和部分自定义输入框也可能不接受 `uitest` 输入。安装默认 Helper 后，可以单次指定粘贴。

```bash
harmony-use type "huabc123" --mode paste
```

SDK、CLI 和 MCP 的输入模式一致。

| 模式 | 行为 |
|---|---|
| `auto`（默认） | 未配置后端时使用 `uitest`。显式配置后，所有非空文本都走粘贴，包括纯 ASCII。 |
| `paste` | 优先使用已配置的后端，否则仅为本次调用探测 `org.harmonyuse.helper/ClipboardAbility`。探测失败会报错，不输入也不提交。 |
| `uitest` | 直接调用系统输入工具，跳过 Helper。 |
| `paste_restore` | 打开前台 Helper 窗口，验证输入框内容后恢复一条本地纯文本。无法验证时需要手动恢复。 |

**普通粘贴需要默认 Helper 0.2.1 或更高版本**，包括已配置默认 Helper 的 `auto`。客户端通过 `hilog` 核对本次写入回执，再通过 `hidumper` 检查本地纯文本的来源、格式与时间戳。旧版默认 Helper 会忽略新写入请求。无法确认时不发粘贴快捷键或回车，此时剪贴板可能已经变化。自定义 Ability 仅校验元数据，无法取得原时间戳时会停止。SDK 注入的后端需要自行确认写入，失败时抛出异常。普通粘贴无法验证目标是否收到文本。需要验证后提交时请用 `paste_restore`，期间避免并发复制。

**关闭 Helper 仍有可能覆盖剪贴板。** 在 HAD-W32（OpenHarmony 7.0.0.130）上，`uitest uiInput inputText` 输入中文时会把文本写入剪贴板。该版本上未配置后端的 `auto` 和 L1 文本探针也会受影响。

设置 `HARMONY_CLIPBOARD_HELPER=org.harmonyuse.helper/ClipboardAbility` 可让 `auto` 使用粘贴，也可指定自定义 `bundle` 或 `bundle/ability`。设置 `HARMONY_CLIPBOARD_HELPER=off` 会关闭环境变量配置和默认探测。SDK 显式传入的 `HarmonyDevice(..., clipboard=...)` 后端优先。探针目标由 `HARMONY_USE_HELPER` 独立控制。

### 可选的剪贴板恢复

在鸿蒙 PC（API 18+，主屏 0）上安装默认 Helper 0.2.0 或更高版本，保持目标窗口在前台。需要窗口最小化按钮可见，且原剪贴板只有一条非空的本地纯文本。格式不支持、Helper 不可用或已设置 `off` 时会停止，不会降级到其他输入方式。

```bash
harmony-use type "huabc123" --mode paste_restore --json
```

Python 使用 `device.type_text("huabc123", mode="paste_restore")`，MCP 使用相同的 `mode`。执行时会打开窗口、点击系统粘贴控件并切回目标。请暂时不要操作设备。继续前请查看 `detail.clipboard`。

- `restored` 表示已在同一个聚焦输入框中确认插入或替换，并收到 Helper 写回成功的状态。只有指定 `submit=true` 且再次检查焦点和内容通过后才发送回车。
- `manual` 表示已发送一次粘贴快捷键，无法确认输入结果。SDK 返回 `ok=false`、`detail.requires_user_action=true`，CLI 退出码为 1，MCP 返回 `isError=true` 并保留 JSON 结果。请暂停自动化，不要自动重试。检查目标，再在 Helper 窗口点击 **Restore clipboard** 恢复或 **Discard snapshot** 放弃。此时不会发送回车。终端和自定义控件请省略 `submit`。HiShell 使用 Ctrl+Shift+V。

原记录仅保存在真机内存，从启动起最多两分钟。关闭窗口、进程退出或超时可能让临时文本留在剪贴板。检测到新复制的内容时会跳过恢复，检查与写回之间仍有竞态。恢复后来源应用和时间戳会改变。待输入文本可能出现在 shell 历史和进程参数中，原剪贴板记录不会回传主机。

## 能力探针（capability probes）

鸿蒙系统迭代快，真机行为与官方文档存在偏差且随 build 变化（实锤对照表见 [docs/device-quirks.md](docs/device-quirks.md)）。`harmony-use probe` 用来验证**当前这台设备这个 build 上各项能力到底通不通**，所有判定都锚定 build 指纹：

```bash
harmony-use probe                          # L0 只读探针
harmony-use probe --level L1               # + 对 helper 靶场的受控注入验证
harmony-use probe --level L2               # 包含 L1 输入操作和额外的深度检查
harmony-use probe --level L2 --save        # 归档报告（~/.cache/harmony-use/probes/）
harmony-use probe --level L2 --diff ~/.cache/harmony-use/probes/probe_<旧报告>.json
harmony-use probe --level L0 --report      # 生成可粘贴到社区的 markdown 报告
```

`--report` 仅输出机型、系统、屏幕、日期、工具版本与各项结论，省略设备地址、原始证据和本机路径。发布前请复核。需要完整数据时，单独使用 `--json` 或 `--diff`。耗时追踪也会省略命令、目标 ID 和错误原文。

**L1 和 L2 都可能覆盖剪贴板，请提前保存重要内容。** 安装 [Helper](helpers/helper_app/README.md) 后，从全新的测试会话开始，期间不要操作设备。手机和平板验证触摸点击、滑动、按键、ASCII 和中文输入，跳过 PC 鼠标专用项。实测数据见 [SGT-AL10 能力矩阵](docs/capability-matrix.md#phones--tablets)。

推荐工作流：**系统升级前 `--save` 存基线，升级后 `--diff` 对比**——输出会明确列出「新解锁 / 回归 / 其它变化」三类能力变化。社区汇聚结果维护在 [docs/capability-matrix.md](docs/capability-matrix.md)，欢迎用 probe-report issue 模板提交你的设备数据。

## MCP 服务器

启动：

```bash
harmony-use-mcp
# 或带安全选项：
harmony-use-mcp --hitl-guard --dry-run

# 等价形式：
harmony-use mcp
python3 -m harmony_use.mcp.server --target 127.0.0.1:5555
```

服务器使用纯标准库实现，通过 stdin/stdout 逐行传输 JSON-RPC 2.0。客户端嵌入进程时不应向 stdout 写日志。

首次连接建议保留 `--dry-run`，先调用 `get_device_info` 核对型号。若客户端找不到命令，使用虚拟环境中 `harmony-use-mcp` 的绝对路径。多设备时将 `args` 设为 `["--dry-run", "--target", "目标ID"]`。确认要执行真实输入后再移除 `--dry-run`。

```json
{
  "mcpServers": {
    "harmony-use": {
      "command": "harmony-use-mcp",
      "args": ["--dry-run"]
    }
  }
}
```

同时连接多台设备时，先用 `harmony-use devices --json` 查出目标 ID，再为客户端配置两个不同名称的 MCP 服务分别绑定 `--target`（建议先保留 `--dry-run` 核对型号）：

```json
{
  "mcpServers": {
    "harmony-pc": {
      "command": "harmony-use-mcp",
      "args": ["--dry-run", "--target", "PC_TARGET_ID"]
    },
    "harmony-phone": {
      "command": "harmony-use-mcp",
      "args": ["--dry-run", "--target", "PHONE_TARGET_ID"]
    }
  }
}
```

Claude Code、Cursor、Devin、Cherry Studio 等支持 stdio MCP 的客户端均可按此方式配置。若从源码目录运行，请使用包装命令设置 `PYTHONPATH` 并选择正确的 Python 解释器。

MCP 入口支持 `--target`、`--hdc`、`--transport cli|auto|server`、`--server-port`、`--dry-run`、`--allow-blocked-keys`、`--allow-device-admin`、`--hitl-guard`，也可以使用环境变量 `HARMONY_TRANSPORT=cli|auto|server`、`HARMONY_HDC_SERVER_PORT`、`HARMONY_DRY_RUN=1`、`HARMONY_ALLOW_BLOCKED_KEYS=1`、`HARMONY_ALLOW_DEVICE_ADMIN=1`、`HARMONY_HITL_GUARD=1`。

MCP 默认提供 **34 个工具**：除原有的 `get_device_info`、`screenshot`、`get_ui_tree`、`click`、`click_element`（支持 `locator`）、`mouse_move`、`drag`、`scroll`、`type_text`、`press_key`、`list_windows`、`focus_window`、`launch_app`、`stop_app`、`list_apps`、`wait`、`annotated_screenshot`、`zoom_screenshot`、`window_screenshot`、`wait_for_change`、`resume_hitl`，以及 5 个只读设备管理工具 `get_top_app`、`get_app_info`、`list_port_forwards`、`get_system_status`、`get_hilog`（需指定 `tag` 或 `domain`，最多 200 行）外，v0.4 新增 2 个多设备管理与切换工具（`list_targets`、`select_target`）以及 6 个语义与组合观察工具（`find_elements`、`wait_for_element`、`expect_element`、`fill_element`、`scroll_into_view`、`observe`）。所有设备级工具均支持可选 `target` 参数，按 target 隔离 `ref`、坐标映射与 HITL 基线，断连设备绝不回退或重放到其他在线设备。开启 `--allow-device-admin` / `HARMONY_ALLOW_DEVICE_ADMIN=1` 后额外暴露 8 个受控管理工具（共 **42 个**）：`connect_device`、`disconnect_device`、`install_app`、`uninstall_app`、`push_file`、`pull_file`、`forward_port`、`remove_port_forward`。

指针类工具默认使用 `coord_space="screenshot"`，也就是把最近一次缩放截图里的坐标映射回物理像素；尚未截图时退化为物理坐标。`click` 支持 `button=left|right|middle` 与 `clicks=1|2|3`；`type_text` 支持同样的截图坐标映射以及 `submit=true` 输入结束后回车。`get_ui_tree` 默认返回适合 LLM 的紧凑文本，可用 `format="json"` 获取结构化结果。

## 架构

```text
harmony_use/
├── transport/       # hdc CLI 与纯 Python server socket 传输、shell_batch、耗时追踪
├── perception/      # 设备属性、屏幕、窗口、指针、截图、UI 树、视觉标号
├── clipboard/       # 剪贴板元数据与可选 Helper 后端
├── adapters/        # Anthropic / OpenAI computer-use 协议适配器
├── actions/         # 键码、鼠标/触摸/键盘输入、应用控制
├── safety/          # 按键屏蔽、干跑、人工输入检测
├── device.py        # HarmonyDevice 高层门面与坐标映射
├── doctor.py        # 首次使用诊断
├── cli.py           # harmony-use 命令行
└── mcp/server.py    # stdio JSON-RPC MCP 服务器
```

底层使用平台命令：`param get`、`hidumper`、`snapshot_display`、`uitest dumpLayout`、`uinput`、`uitest uiInput`、`bm`、`aa`。

## 传输模式与耗时追踪

项目同时提供传统 `hdc` CLI 传输和纯 Python 标准库实现的 `HdcServerTransport`（直连本机 `hdc` server TCP 端口，省去逐条命令拉起子进程的开销，并通过 `shell_batch` 合并只读查询）：

- `--transport cli`（当前默认）：通过子进程调用 `hdc` 可执行文件。
- `--transport auto`：扫描候选本机 `hdc` server 端口（含鸿蒙 PC 上 `+10000` 偏移端口如 `18710`）并校验 `OHOS HDC` 横幅；**仅在连接/握手阶段**失败时回退到 `cli`，命令一旦发出绝不回退重跑。
- `--transport server`：严格使用本机 `hdc` server socket，不可达时直接抛出 `TransportError`，绝不自行拉起 `hdc` server。在无可用 `hdc` CLI 二进制的沙盒环境中，可在宿主机启动本地 TCP `hdc` 守护进程（`hdc -m -s ::ffff:127.0.0.1:8710`，鸿蒙 PC 上默认映射端口为 `18710`），再通过 `harmony-use --allow-device-admin --transport server connect <ip:port>` 连接目标设备（注意 `--server-port` 指的是本机 HDC server TCP 端口，而非设备的 `--target` 端口）。

可通过 CLI/MCP 参数（`--transport`、`--server-port`）、Python `connect(..., transport="auto", server_port=...)` 或环境变量（`HARMONY_TRANSPORT=auto`、`HARMONY_HDC_SERVER_PORT`）切换。`harmony-use doctor`、`harmony-use selftest` 与 `harmony-use probe` 会报告当前生效的 `transport` 以及发生回退时的 `fallback_reason`。

### 耗时追踪（`HARMONY_TRACE=1`）

设置 `HARMONY_TRACE=1` 会将每次传输调用的模式、操作、退出码和耗时（ms）输出到 `stderr`（也可通过 `HARMONY_TRACE_FILE=/path/to/trace.log` 写入日志文件），绝不污染 `stdout`，可安全用于 CLI `--json` 与 MCP stdio：

```bash
HARMONY_TRACE=1 harmony-use --transport auto selftest --json
```

在真机（无线或 `127.0.0.1` 本机回环）上验证 CLI 与 Socket 差分一致性、回退逻辑及 `hdc` server PID 不变：

```bash
PYTHONPATH=src python3 scripts/diff_test_transport.py --target "$HARMONY_TARGET"
```

## 文本输入边界

`uitest uiInput inputText` 在 ArkUI 输入框中支持 UTF-8（包括已验证的中文场景），但不保证覆盖所有终端、Electron 或自定义输入控件。纯 Python `HdcServerTransport`（`--transport auto|server`）可直连运行中的本机 `hdc` server 避免逐条命令启动子进程；默认传输保持 `cli`。

## 路线图

我们希望开发者、测试工程师和 AI Agent 通过 SDK、CLI 和 MCP 使用同一套可靠的真机操作能力。核心包保持零必需第三方 Python 运行时依赖。HDC Socket 传输和设备管理已经可用。

| 版本 | 优先工作 |
|---|---|
| v0.3.0 首次公开发布 | 验证窗口焦点、改进错误提示、点击前重新定位元素、验证手机输入、简化安装与自检、发布软件包和示例。 |
| v0.4.0 语义定位与组合观察 | 惰性 `Locator`、自动等待与 `expect`、单次发送 `click`、整值回显校验 `fill`、限定容器 `scroll_into_view`、按需本地 `FailureCapture`、三端统一错误契约与同屏组合 `observe`。 |
| v0.5 开发者工具 | 本地 Inspector、点选生成代码、录制和回放。 |
| v0.6 AI Agent | 精简界面变化信息、错误恢复、人工接管和真机任务基准。 |

目标是完成 HDC 授权后 5 分钟内完成首次操作，固定真机任务集成功率达到 95% 以上，已覆盖场景零假成功。各系统版本的实测结果见[设备能力矩阵](docs/capability-matrix.md)。

## 开发

离线测试不会向真实设备注入输入：

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## 许可证

MIT License，详见 [LICENSE](LICENSE)。
