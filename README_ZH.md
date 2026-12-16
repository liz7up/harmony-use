# harmony-use

[English](README.md) | [中文](README_ZH.md)

面向 **HarmonyOS PC、平板和手机** 的 Computer Use 工具包，为 Python 程序、命令行用户以及兼容 MCP 的 AI Agent 提供统一的真机感知与控制能力。**核心包与 MCP 服务器仅依赖 Python 3.10+ 标准库**（零必需第三方依赖；视觉标号与裁剪可通过可选 `Pillow` 扩展 `vision` 开启）。

> [下载 0.4.1](https://github.com/liz7up/harmony-use/releases/tag/v0.4.1) · [示例列表](examples/README.md) · [更新记录](CHANGELOG.md) · [贡献指南](CONTRIBUTING.md) · [安全反馈](SECURITY.md)

## 核心特性

- **WorkBuddy 鸿蒙端适配（沙盒开箱即用）**：专为鸿蒙 PC 沙盒 Agent 客户端打造（如 `uid=20020202` 下的 WorkBuddy，直接运行 `hdc` CLI 或 `devecocli device|run|log|ui` 会触发 UDS `ret:-13` 失败）。
  - `harmony-use bridge`：在 HiShell（用户域）一键启动或复用本机 TCP HDC server（支持 `--status`、`--port`、`--connect`、`--dry-run`）。
  - `harmony-use init workbuddy`：一键安装 WorkBuddy Skill（`devecocli` 负责离线 `build`/`check`/`signature`，`harmony-use --transport server` 负责真机操作），并将精简版 MCP 配置原子合入 `~/.workbuddy/mcp.json`。
  - 默认 `auto` 传输：优先探测本机 TCP HDC server（`8710` / `18710`），仅在连接/握手阶段回退 `cli`，命令发出后绝不重放。
- **语义定位与同屏组合观察（`observe`）**：在 SDK、CLI 与 MCP 三端提供一致的惰性 `Locator`、自动等待与 `expect` 断言、单次派发核验点击、整值回显校验 `fill`、限定容器 `scroll_into_view` 及原子化同屏 `observe`。
- **多端感知与输入控制**：缩放/原分辨率截图、紧凑无障碍 UI 树、窗口检查与遮挡窗口唤起（`focus --activate`）、键鼠/触摸/UTF-8 文本输入（支持可选 Helper 剪贴板粘贴与恢复），以及可选 Pillow 视觉标号（`[vision]`）。
- **纯标准库 MCP 服务器与模型适配器**：基于 stdin/stdout 逐行 JSON-RPC 2.0，提供 `--profile full`（34/42 工具）与 `--profile compact`（14/22 核心工具）、多设备 `list_targets` / `select_target` / 单次调用 `target` 隔离，并内置 `AnthropicComputerAdapter` 与 `OpenAICUAAdapter`。
- **Fail-Closed 安全门禁与能力探针**：默认屏蔽高风险系统按键，设备管理操作需显式开启 `--allow-device-admin`，支持 `--dry-run`、`--hitl-guard`、`hilog`/trace 脱敏及基于硬件实测的 `harmony-use probe`（`L0`/`L1`/`L2`）。

## 安装指引

### 环境要求

1. **Python 3.10+**
2. 主机已安装 **OpenHarmony / HarmonyOS `hdc`**（通过 `--hdc`、`HARMONY_HDC_PATH`、`PATH` 或 DevEco SDK 自动发现）
3. 目标设备已开启**开发者模式**并完成 **HDC 调试授权**

### 从 PyPI 安装

```bash
python3 -m venv .venv
source .venv/bin/activate   # Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install harmony-use
# 可选视觉扩展（SoM 标号截图、区域裁剪、像素对比）：
python -m pip install "harmony-use[vision]"
```

### 从源码安装

```bash
git clone https://github.com/liz7up/harmony-use.git
cd harmony-use
python3 -m pip install .
```

### 首次验证

```bash
harmony-use doctor
harmony-use screenshot --out shot.jpeg
```

连接多台设备时，请通过 `--target 目标ID` 或 `HARMONY_TARGET=目标ID` 指定设备（可用 `harmony-use devices --json` 查看）。

### WorkBuddy 鸿蒙端配置（HarmonyOS PC）

1. 在 **HiShell**（用户域）运行一次以下命令启动本机 TCP HDC bridge：
   ```bash
   harmony-use bridge
   # 可选：同时连接无线设备（需开启 --allow-device-admin）
   harmony-use --allow-device-admin bridge --connect <ip:port>
   ```
2. 一键装配 WorkBuddy Skill 与精简版 MCP 配置（支持 `--dry-run` 预览与 `--server-port`）：
   ```bash
   harmony-use init workbuddy
   ```
3. 新建 WorkBuddy 会话或重启 WorkBuddy，即可加载 `~/.workbuddy/mcp.json` 开始真机操作。

### MCP 客户端配置

在 Claude Code、Cursor、Devin、Cherry Studio 等支持 stdio MCP 的客户端中配置 `harmony-use-mcp`：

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

确认无误后移除 `--dry-run` 即可执行真实输入；如需使用 `install_app`、`connect_device`、`push_file` 等设备管理能力，请额外传入 `--allow-device-admin`。

## 文档与示例

- [12 个可运行示例（SDK、MCP、Anthropic/OpenAI 适配器）](examples/README.md)
- [Agent Skill 参考](skill/SKILL.md)
- [设备能力矩阵](docs/capability-matrix.md) 与 [真机差异对照表](docs/device-quirks.md)
- [隐私与脱敏说明](docs/privacy.md)
- [可选 Helper 工程（探针与剪贴板）](helpers/helper_app/README.md)
- [更新记录](CHANGELOG.md) · [贡献指南](CONTRIBUTING.md)

## 许可证

MIT License，详见 [LICENSE](LICENSE)。
