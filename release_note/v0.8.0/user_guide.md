# Austere v0.8.0 用户指南

> 0.8 未单独发布，内容已并入 [v0.9.0 用户指南](../v0.9.0/user_guide.md)。本文保留为历史快照。
>
> 本文是 0.8.0 的版本快照，当前处于发布准备阶段，尚无本次确认的发布日期或平台产物。
> [中文更新日志](changelog.zh.md)与[英文更新日志](changelog.md)描述相对 v0.7.0 的变化。
> 链接到 `doc/` 的文档会继续随源码演进；以后使用本版本时，应以对应发布提交中的文档为准。

## 从 v0.7.0 升级前

**这不是无缝兼容升级。** 请先完成以下准备：

1. 停止相关 Austere 进程，备份持久化数据和配置。默认存储在 `~/.austere/`：
   `runs.sqlite3` 是索引，`runs/<run_id>/` 保存每个 run 的数据及关联资源；只备份索引不足以恢复会话。
   自定义 `run_store_path` 或资源目录时一并备份。备份可能含敏感业务内容或凭据，保持本地并限制访问，不上传到仓库。
2. 如需继续旧会话，保留独立的 0.7.0 Python 环境、旧版产物和数据副本，不让新旧进程同时操作同一存储。
   **0.8.0 只接受快照 schema v6，拒绝 v0.7.0 的 v5，没有迁移器。** 备份不等于新版可直接恢复，
   不要手工修改 schema 数字；新版会话也不能作为旧版可读的降级承诺。
3. 修改旧 SDK 调用与导入，见[SDK 迁移](#sdk-migration)。不要继续使用 `Client(provider=...)`、
   `ask(..., workspace=...)` 等旧扁平配置参数，或导入 `AskResult`。
4. 将 `/compact force` 改为 `/compact`。正数有效 `token_budget` 必须大于 40,000，
   `compact_threshold` 必须为 `(0, 1]` 内的有限数。关闭自动触发可用 `token_budget <= 0`，
   但不会绕过供应商上下文窗口限制。
5. 若直接调用第一方工具，`web_fetch` 现在要求 `query` 和 `url`，不再接受旧的输出长度/重定向参数。
   它返回独立阅读器的答案，会产生模型调用，不是单纯下载网页文本。
6. 若依赖规划阶段的旧只读白名单，请重新检查审批与沙箱配置。0.8.0 计划阶段沿用普通工具权限，
   `auto` 模式也会自动批准计划提交；需要人工审阅时使用 `manual` 或 `auto_edits`。

## 安装与启动

### 源码使用

要求 Python ≥ 3.12 和 [uv](https://docs.astral.sh/uv/)。在准备好的 0.8.0 源码目录中安装依赖：

```bash
uv sync
```

在需要处理的项目中启动，以下路径需替换为实际路径：

```bash
cd /path/to/your/project
uv run --project /absolute/path/to/Austere austere
```

`uv sync` 不安装全局命令。`--project` 也不会把当前工作目录切换到 Austere 仓库。

### 平台 wheel（正式产物可用后）

本次准备不构建 wheel。拿到已验证的 0.8.0 wheel 后，先检查版本、Python ABI、操作系统和架构。
当前 CI 只产 CPython 3.12 / Linux x86_64；其他平台须独立构建验证。
源码的 Python ≥ 3.12 要求不代表同一个 wheel 能用于所有 Python 版本。

以下为模板，`WHEEL_PATH` 必须替换为实际产物路径，不是现有下载地址或文件名：

```bash
WHEEL_PATH=/absolute/path/to/validated-wheel.whl
uv tool install --python 3.12 "$WHEEL_PATH"
```

已经用 uv tool 安装并完成备份、确认不需保留该旧环境时，可升级对应工具安装：

```bash
uv tool upgrade austere --from "$WHEEL_PATH"
```

需要保留 0.7.0 时，不要覆盖旧安装；使用独立环境和数据副本。普通虚拟环境也可通过
`uv pip install --python /path/to/venv/bin/python "$WHEEL_PATH"` 安装；Windows 需使用实际的 `Scripts/python.exe` 路径。

### 凭据和配置

- CLI 从**启动工作目录**加载 `.env`，其同名值覆盖已有 shell 变量；不要提交真实凭据。
  检查 key 时只报告“已设置/未设置”，不要打印值、长度或变换结果。
- 模型与生成参数放在 `~/.austere/setting.json`。缺文件用内置默认，文件格式错误则明确失败。
  SDK 是否加载环境文件由 `ClientConfig` 控制，不要推定所有嵌入方式都与 CLI 相同。
- 配置内容和模型能力以[配置参考](../../doc/setting_json/README.md)及
  [配置示例](../../doc/setting_json/setting.example.json)为准；外部 MCP 仍需显式
  `--mcp-config`，参见[MCP 配置](../../config/README.md)。

## 0.8.0 日常操作

### 全屏、复制与详情

stdin/stdout 均为 TTY 且 TERM 不是 dumb 时使用全屏界面，其他情况使用文本输出。

| 操作 | 用法与限制 |
|---|---|
| 发送与换行 | Enter 发送，Ctrl+J 换行；Shift+Enter 仅在终端链路支持且协商成功时可用 |
| 查看历史 | 滚轮、PageUp/PageDown；Ctrl+Home 到开头，Ctrl+End 回到底部并跟随 |
| 复制 | 聊天区拖选，跨屏选择后释放自动复制可见文字；隐藏或截断内容不自动导出 |
| 完整工具输出 | Ctrl+O 切换摘要/详情；输出保存失败时不能将摘要当作完整日志 |
| 图片 | `/attach <path>` 或 Alt+V/可用的 Ctrl+V；PNG/JPEG/GIF/WebP，单图最大 10 MiB |
| 停止 | Esc 按焦点取消选区/面板/排队输入或停止当前执行；停止不是回滚 |

SSH 通过 OSC 52 请求复制；`copy request sent` 不表示本地客户端已经接受。
终端、tmux/screen 权限及嵌套链配置见 [SSH 复制配置](../../doc/tui_contract.md#ssh-复制配置)。
不承诺 macOS Terminal、Windows 或所有 SSH 链路都支持物理 Shift+Enter，不能仅凭终端名称判定。

剪贴板图片由 `[image #N]` 占位绑定本次提交，删除占位会丢弃对应附件。
模型需支持图片；`read_file` 将图片作为视觉输入时还要求显式 `vision=true`，否则只返回元数据。

### 模型和角色

- `/model` 选择启动时已加载且启用的模型，再选择推理选项并确认，不重新读取 settings。
- `/effort` 打开强度菜单；`/effort high` 选择相应值，`/effort default` 恢复当前模型配置默认值。
  选项受模型能力和配置限制，协议推荐不保证远端接受。切换仅本进程有效，重启回启动配置。
- 符合条件的 delta 前参数拒绝可通过同模型 `/effort` 后显式 `/resume` 修复；
  这不表示所有报错都能用 effort 修复，也不会自动重放已完成工具。
- `--list-prompts` 查看角色；`--prompt security` / `--prompt intelligence` 选择随包预设，
  `--prompt react` 回到默认角色。
- 自定义 persona 是整体替换默认角色文案，包括安全提示，不会改变程序工具权限。
  配置与保留名见[角色设置](../../doc/setting_json/README.md#角色设置)。
  内置 explorer 不继承主会话 persona。

### 计划、恢复与后台工作

- `/plan <task>` 发起规划，调查与验证遵循普通审批/路径/沙箱策略。草稿不授权实施，裸 `/plan` 退出也不表示批准。
  `manual` / `auto_edits` 下提交计划需审核，`auto` 可以自动批准。
- `/compact` 立即摘要压缩，无参数。原始历史和审计信息不因压缩删除，失败时保留原历史。
- `/save` 保存，`/runs` 列出存档；`/resume` 继续可恢复节点，正常等待输入的会话应发送新消息。
  这些操作不提供 v5 → v6 迁移。
- `/rollback` 可选择只恢复会话，或同时恢复受追踪工作区文件。精确文件回滚只覆盖第一方
  `write_file` / `update_file`；shell、Git、网络、区外写入或 MCP 副作用不保证可逆。
- 后台 shell / explore 完成会通知；停止当前轮不终止独立后台任务。任务状态栏面板可查看或显式终止任务。
  explore 用于事实取证，最终判断由主 agent 负责；任务本身不跨进程恢复。
- 会话提醒只在交互 TTY 且 auto-wake 开启时提供，可一次性或有限重复。它不是持久定时服务，
  不保证准点执行，也不授权后续动作。stop 保留提醒；退出、clear、load、rollback 使其失效，恢复不重建。
- `/clear` 新建 run，不删除旧存档，也不会终止后台 shell；需要停止旧 run 的任务时先显式终止。

权限边界仍然重要：Linux/macOS CLI 默认优先写沙箱，Windows 与 SDK/headless 默认 host。
沙箱不隔离网络或所有读取；`auto` 会跳过普通人工审批，LLM 安全审查不是安全证明。
详细用法见[当前用户指南](../../doc/user_guide.md)。

### 网页与技能

- `web_fetch(query, url)` 使用独立阅读器，问题应包含它需要的上下文。缓存网页材料按 run 复用且无 TTL，
  后续回答不代表重新抓取；需要最新材料时不能把旧缓存当实时来源。PDF、图片、本地文件不支持。
- `research-graph` 维护证据、假设和调查任务，可进行有限反事实及条件场景计算，导出 HTML 等格式。
  研究图不参与会话 `/rollback`，见[研究图契约](../../doc/research_graph.md)。
- `chrome-screenshot` 使用 Playwright 和已安装 Chrome 检查本地文件或回环服务。
  默认安装不包含 `browser` extra；有需要且同意安装后，在源码环境用 `uv sync --extra browser`，
  已安装发行包则使用相应包管理器给原环境添加 extra，保持 Austere 版本不变。
  不自动下载 Chrome，不复用日常登录态，也不把本地入口约束当作网络隔离。
- `/skill list` 列表，`/skill reload` 刷新发现；技能资源可通过 `austere://skills/<name>/...` 读取，
  该 URI 不是可直接传给 shell 的脚本路径。

<a id="sdk-migration"></a>
## SDK 迁移

### 配置与返回类型

旧版写法（仅用于对照，不适用于 0.8.0）：

```python
# v0.7.0: inside an async function
result = await austere.ask("分析项目", workspace=".", provider="deepseek")
async with austere.Client(workspace=".", provider="deepseek") as client:
    result = await client.ask("分析项目")
```

0.8.0 使用 `ClientConfig`。以下脚本要求已配置相应模型凭据；执行会调用真实服务，发布文档检查不会运行它：

```python
import asyncio

import austere


async def main():
    config = austere.ClientConfig(workspace=".", provider="deepseek")
    result: austere.TurnResult = await austere.ask("分析项目", config=config, timeout=120)
    print(result.answer, result.status, result.finish_reason)

    async with austere.Client(config) as client:
        first = await client.ask("分析项目结构", timeout=120)
        second = await client.ask("继续检查测试覆盖", timeout=120)
        assert first.run_id == second.run_id
        print(second.answer)
        print(len(second.messages), len(client.history().messages))


if __name__ == "__main__":
    asyncio.run(main())
```

同时将 `AskResult` / `SDKStatus` 的导入或类型注解改为 `TurnResult` / `TurnStatus`。
`TurnResult.messages/tool_calls/artifacts/usage` 是本次执行增量，累计可见历史用 `client.history()`。
`completed` 表示本次执行完成，不等于整个会话永久结束；是否可恢复执行看 `can_resume`。

### 宿主程序还需处理的契约

- `Client.stream()` / `resume_stream()` 必须用 `async with`，持续由单消费者读取；
  `text_reset` 清空失败尝试的文本，`message_completed` 是替换而不是追加。
- 无审批回调时默认拒绝并停止，无问答回调时取消。用异步 `on_approval` / `on_question` 接入实际 UI，
  不要为迁移方便直接改为全部自动批准。`on_denied="continue"` 必须配有限 max_steps 或 timeout。
- `AustereExecutionError` 提供 code、run/turn ID 和 partial_result；流先交付错误终态再传播异常。
  配置、存储和缺失 run 有单独异常类型。timeout 含交互等待，不含 Client 启动；停止不撤销已发生副作用。
- `load_run(run_id)` 只加载明确 ID，不接受 SDK 的 `"latest"`，也不自动执行。
  `can_resume` 为真时可调用 `resume()`；等待普通输入的会话用 `ask()` 继续。
- 单个 Client 属于一个 asyncio loop，不支持重叠执行；显式 close 后不能重启。

流式、交互和恢复的完整示例见 [SDK 示例](../../doc/sdk_examples.md)，详细语义见
[SDK 契约](../../doc/agent_reference.md#sdk-api)。

<a id="release-checklist"></a>
## 发布准备与后续门禁

本次范围是本地版本元数据、文档和源码测试，不是正式发布。不构建 wheel、不提交、不创建或推送 tag、不上传产物。
正式发布日期与下载链接须在产物确认后补充；下列命令是校验入口，不代表这些检查已经通过。

### 源码与文档校验

```bash
uv run pytest -q -ra
uv run ruff check .
uv run ruff format --check .
uv lock --check
uv run python scripts/check_version_tag.py v0.8.0
```

同时核对中英文日志、SDK 示例签名、链接与锚点。记录实际失败和 skip 原因，不能将平台条件跳过当作验收。

### 本次之后仍需完成

- 在目标平台构建 wheel，检查包内容并在干净环境执行已安装 wheel 的 runtime smoke。
  使用[构建指南](../../doc/gitlab_ci.md)中的现有流程；构建前检查清理范围，不能随意删除旧 `build/`、`dist/` 或已安装环境。
- 完成真实终端的全屏滚动、Ctrl+O、审批、Shift+Enter、本地与 SSH/tmux 剪贴板检查。
  源码测试、模拟按键或 PTY 通过不能替代物理终端与客户端剪贴板验收。
- 确认最终发布提交、日期和目标平台产物；更新本文及中英文日志的发布状态。
- 经另行授权后提交、创建并推送 `v0.8.0`。现有 tag 流水线会自动构建 Linux x86_64 wheel、
  上传到 generic package registry 并创建 GitLab Release。
- 现有 CI 的 Release 描述只有平台说明，正式发布时需另行附上中英文更新日志或链接，
  并核实实际产物可下载。不要把“tag 已推送”当作整条发布链路成功。
