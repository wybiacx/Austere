# GitLab CI/CD

`.gitlab-ci.yml` 是仓库唯一生效的流水线定义。本文说明它为什么这么设计、首次接入需要做什么、以及日常怎么用它发版。

## 为什么需要这条流水线

源码测试通过不能代替发布物验证；执行耗时取决于机器、依赖和测试规模，不在本文冻结秒数。

真正的动机是**打包回归本地测不出来**：测试跑的是源码树，而发布物是 Cython 平台 wheel。`setup.py` 的 `COMPILED_PATTERNS`、`__init__.py` 保留规则、`[tool.setuptools.package-data]` 里的内置 skill 和角色 Markdown，任何一条坏掉，**测试会全绿而 wheel 已经损坏**。

发布验证分为两层：`scripts/check_platform_wheel.py` 检查产物结构，包括 wheel 不是 `py3-none-any`、编译扩展存在且源码没有泄露、内置 skill 和角色数据文件完整、Host 的 Python 启动入口与 `protocol.ts` 完整、METADATA 恰好一份且不超过 6000 字节、没有混入内部术语和 key 名；`scripts/check_wheel_runtime.py` 在安装 wheel 的干净环境中实际调用编译模块，覆盖模型选择、工具输出标题、详情视口与惰性分页、恢复参数解码、历史元数据归一化、角色加载及内置技能。Host 检查通过真实 stdio 子进程和本地模拟模型服务，验证会话打开、回合启动与结束、暂停后续跑、关闭与进程退出。后者用于捕获源码测试发现不了的 Cython 注解类型检查/转换差异，不能用 import 或 `--help` 冒烟替代。两层都进入发布流水线和本地默认构建。

编译与隔离安装比源码检查更昂贵，`build:wheel` **只在 tag 上自动跑**，MR 上手动触发。
因此**修改 setup.py、package-data 或随包技能/角色的 MR 必须手动运行 build:wheel**，否则回归可能到发布时才暴露。
这条流程要求目前不由 CI 自动强制；瞬态失败可重试同一 job，源码或版本问题需走正常修复/发布流程，不默认删除重推已发布 tag。

## 覆盖范围

CI 只产出 **Linux x86_64** wheel。macOS 与 Windows wheel 仍由本地 `uv run python scripts/build_wheel.py` 产出 —— 这是 runner 平台决定的，不是设计取舍。

## 流水线结构

三个 stage，只在 MR、默认分支、tag 上触发（feature 分支裸 push 不跑，避免和 MR pipeline 双跑）。

| stage | job | 触发 | 作用 |
| --- | --- | --- | --- |
| verify | `verify:static` | 全部 | 版本格式与日期校验 + `ruff check` + `ruff format --check` + `uv lock --check` |
| verify | `verify:test` | 全部 | 全量 `pytest` |
| verify | `verify:version` | 仅 tag | tag 与 `[project].version` 一致性 |
| build | `build:wheel` | tag 自动；MR 手动 | Cython wheel + 产物门禁 + 安装冒烟 |
| release | `release:upload` | 仅 tag | wheel 上传 generic package registry |
| release | `release:create` | 仅 tag | 建 GitLab Release 并挂下载链接 |

MR 与默认分支默认运行 verify，build 仅 tag 自动执行。编译范围以 setup.py 为准，
`__init__.py` 和随包 skill scripts 等有明确豁免；不在本文维护会随源码增长失效的模块数量与耗时。

MR 手动构建与 tag 自动构建复用同一 job，能提前发现同一路径的打包回归；
不保证后续提交、依赖或外部服务变化不会导致发布失败。手动 job 的 `allow_failure: true`
避免未点击时 pipeline 被阻塞，也意味着维护者必须检查手动构建本身的结果。

## 首次接入：装 Runner

在 Ubuntu 22.04 上（需已有 docker）：

```bash
curl -L "https://packages.gitlab.com/install/repositories/runner/gitlab-runner/script.deb.sh" | sudo bash
sudo apt install -y gitlab-runner
sudo gitlab-runner register --url https://<gitlab-host> --token <项目 Settings → CI/CD → Runners 的 token>
```

register 交互中需要注意的三项：

- executor 选 **docker**（不会把编译产物洒在宿主机上）
- 默认镜像填 `python:3.12`
- tag 可留空（`.gitlab-ci.yml` 不绑 runner tag）

然后编辑 `/etc/gitlab-runner/config.toml` 提高并发，否则同一 stage 的 job 会排队串行（MR pipeline 的 verify 有 2 个 job，tag pipeline 有 3 个）：

```toml
concurrent = 4
```

最后在 runner 主机上预热构建镜像（约 2.4 GB，首次拉取较慢）：

```bash
docker pull quay.io/pypa/manylinux_2_28_x86_64
```

## 日常使用

**开 MR**：无需任何操作，verify 自动跑。改了打包相关文件时，在 pipeline 页面手动点一次 `build:wheel`；它产出的 wheel 作为 artifact 保留一周，可直接下载安装验证。

**发版**：

1. 按[版本机制](#project-version)更新版本，并同步 `uv.lock`
2. 完成提交前检查，提交并合入默认分支
3. `git tag v<version> && git push origin v<version>`

tag pipeline 会先校验版本号，再编译、上传、建 Release。版本号写错时 `verify:version` 会在**编译开始之前**就失败。

CI **不需要任何 API key**：没有测试依赖真实 provider，git 相关测试自带 repo-local 的 `user.email` / `user.name`（见 `tests/helpers/git_tools.py`），镜像里有 `git` 二进制即可。

`verify:test` 安装 Node.js、npm、tmux 和 screen，并安装锁定的 Host TypeScript 测试依赖，
覆盖 TS 严格类型检查、HTML 阅读器 JavaScript 交互与真实复用器 OSC 52 回归。
本地测试依赖准备见 [Host TS 验证说明](host_protocol.md#host-typescript)；缺少 TS 编译器时测试明确失败。
其他按能力跳过的测试不能当作平台验收。研究脚本仍只依赖 Python 标准库。

<a id="project-version"></a>
## 版本机制

`pyproject.toml` 的 `[project].version` 是唯一版本来源，格式为 `aaa.bbb.YYMMDD`。
前两段由维护者手工设定，日期段按 **UTC+8** 生成。例如，前两段为 `0.8`，
2026 年 10 月 11 日生成 `0.8.261011`，2027 年 1 月 1 日生成 `0.8.270101`。
各段使用无前导零的十进制整数；六位日期对应 2010–2099 年，并且必须是有效日历日期。
CLI、Python 包元数据与 wheel 使用同一版本，Git tag 使用 `v<version>`。

在提交前运行（脚本仅依赖 Python 3.12 标准库；更新还需要 `uv`）：

```bash
python scripts/project_version.py update
python scripts/project_version.py check --today
uv lock --check
```

`update` 保留当前版本的前两段，调用 `uv version --no-sync` 更新项目版本并重新锁定项目，
不请求依赖升级，也不安装或同步开发环境。检查 diff 后，将 `pyproject.toml` 与 `uv.lock`
一起提交。调整前两段时，先手工修改 `[project].version` 的前两段，再运行此命令。
若锁定失败，命令会失败；修复原因后重跑，并确认两个文件一致，不提交半完成的更新。

每次提交前都检查日期；同一天重复提交可以使用同一版本，无需制造版本差异。
同一个版本只对应一次发布，不覆盖已发布产物或重写已发布 tag。
需要同一天再次发布时，由维护者提高前两段之一。日期更新命令拒绝将已有版本倒退。

版本在更新命令执行时写入源码；启动程序、构建 wheel 和重跑 CI 都不动态生成日期。
CI 使用 `python scripts/project_version.py check` 检查格式和日历日期，tag 校验再要求
与源码版本完全一致。CI 不要求版本日期等于运行当天，因此旧提交和跨日发布可重跑。
`austere --version` 继续读取安装包元数据；源码版本更新后，使用 `uv run austere --version`
同步可编辑安装并查看新版本。

## build job 里三条不能改的约束

**一、必须锁死镜像自带的解释器。** job 里设了 `UV_PYTHON=/opt/python/cp312-cp312/bin/python` 并传 `--no-python-downloads`。不这么做的话 uv 会下载自己托管的可移植 Python，编译出的扩展将失去 manylinux 兼容性，装到 Ubuntu 22.04 上会因 glibc 不匹配而失败。manylinux_2_28 镜像的 glibc 是 2.28，Ubuntu 22.04 是 2.35，向下兼容成立。

**二、`auditwheel repair` 不能省。** `uv build` 产出的 wheel 标签是 `linux_x86_64`，pip 不会从索引安装这种标签的 wheel。repair 会把它重写成 manylinux 标签。

**三、wheel 文件名不可硬编码。** repair 可产出多标签文件名，例如下面的历史形状（不是当前版本承诺）：

```
austere-0.6.0-cp312-cp312-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl
```

所以 `release:upload` 用 `basename` 动态取名，再通过 dotenv 把 `WHEEL_NAME` / `WHEEL_URL` 传给 `release:create` —— `release:` 关键字读不到 script 里的 shell 变量，这是必须拆成两个 job 的原因。

## 本地验证编译后的运行行为

`uv run python scripts/build_wheel.py` 默认在独立临时目录构建本次 wheel，检查内容后，用相同 Python 创建干净临时环境，安装该 wheel 及运行依赖，再以 `-I` 执行运行检查。全部通过才将产物放入 `dist` 或 `--out-dir`；任一步失败则命令失败并清理临时环境，不替换开发环境或现有 `uv tool` 安装。依赖安装可能需要联网并增加构建时间。`--skip-check` 只跳过包内容检查，运行时检查仍会执行。

也可以单独复查已有产物。例如在 Linux/macOS 上，`WHEEL_PATH` 应指向待检查的 wheel，`SMOKE_DIR` 应为新建的临时环境目录，并使用与 wheel ABI 匹配的 Python：

```bash
python -m venv "$SMOKE_DIR"
"$SMOKE_DIR/bin/python" -m pip install "$WHEEL_PATH"
"$SMOKE_DIR/bin/python" -I "$PWD/scripts/check_wheel_runtime.py"
```

Windows 使用临时环境中的 `Scripts/python.exe` 和脚本绝对路径执行同样的 `-I` 检查。不要替换全局安装或开发环境。验证结束后只清理本次创建的临时环境和产物。

`-I` 排除当前目录、`PYTHONPATH` 和用户 site-packages 的干扰；脚本还会验证目标模块位于已安装包目录，并默认要求 `.so`/`.pyd`，误用源码或 editable checkout 时明确失败。检查使用内存配置及临时 settings 文件，不需要 API key，不读取用户 `setting.json`，不调用模型服务，也不启动交互 REPL。它覆盖非空/空 provider 配置、候选过滤与初始选择保留，以及工具输出的最新行数文案、失败状态和附加说明。详情视口检查使用真实 `DetailRows`，验证首次返回、缓存命中、展开/折叠和仅渲染可见页；恢复检查验证对象及非对象 JSON 的解码与参数匹配；元数据检查覆盖普通字符串、字符串子类和 `StrEnum` 的归一化。这些无头检查不替代安装包的实际终端按键演练。

三个 LLM adapter 都会实际构造 SDK 客户端，检查超时类型、四项超时值及 SDK 重试关闭状态，再通过
HTTPX2 MockTransport 验证普通响应、SSE 流、结束事件与用量。MCP 检查启动真实 stdio 子进程，
验证工具发现、输入 schema、成功/失败结果及连接关闭。检查不访问真实模型或远程 MCP 服务。

纯 Python wheel 可使用同一运行检查，显式传入 `--pure-python`。此模式要求模块为已安装的 `.py`，
仍拒绝从源码树加载；它不替代平台 wheel 的编译模块验证：

```bash
AUSTERE_BUILD_CYTHON=0 uv build --wheel --out-dir dist/pure
# 在独立临时环境安装生成的 wheel 后执行：
"$SMOKE_DIR/bin/python" -I "$PWD/scripts/check_wheel_runtime.py" --pure-python
```

角色检查还会从安装包读取 `security`、`intelligence` 正文并验证 framework contract，解析只含内置 `prompts.active` 的临时配置，以及调用编译后的 CLI `--list-prompts`。CLI 检查注入临时配置，不读取真实用户配置或 `.env`，不初始化模型或会话。

研究图检查通过 ToolExecutor 验证技能 URI 读取，再复制技能到临时目录，以隔离且不加载 site-packages
的 Python 执行独立脚本，覆盖建图、字段修改、校验和 JSON/Markdown/Mermaid/HTML 渲染。
内容检查要求参考文档、脚本及阅读器资源完整；仅技能 scripts 目录的 Python 源码豁免编译和泄漏检查。

## 运行依赖升级

运行依赖以最新稳定主版本为维护目标，按 SDK、MCP、TUI/其他运行功能分批适配和验证。
`pyproject.toml` 的下限记录本项目验证的版本，上限限制到下一主版本；`0.x` 依赖按次版本限制。
版本范围不能保证兼容，更新后仍需运行相关测试。构建工具的已知兼容限制独立维护，不能直接移除。

`uv.lock` 保存开发与 CI 使用的准确依赖组合。wheel 只携带发布依赖范围，普通安装不会复用项目锁文件。
定向升级使用 `uv lock --upgrade-package <name>` 或 `uv sync --upgrade-package <name>`，每批运行相关测试。
交付前按 [AGENTS 验证规范](../AGENTS.md#verification-policy) 运行完整检查，并将 wheel 安装到干净环境，
用该次安装解析出的依赖执行运行检查。源码测试通过和安装依赖解析成功都不能替代此步骤。

## 排错

**manylinux 镜像拉不动/很慢**：在 runner 主机预热 `docker pull`，或给 docker 配 registry mirror。拉过一次之后走本地缓存。

**pip 安装依赖慢**：`.gitlab-ci.yml` 顶部 `variables` 里预留了注释掉的 `PIP_INDEX_URL` / `UV_DEFAULT_INDEX`，取消注释换成国内源即可。

**`release-cli` 镜像拉不到**：`.gitlab-ci.yml` 末尾注释里给了等价的纯 curl 写法（直接调 Releases API）。删掉 `release:create`，把那段追加到 `release:upload` 的 script 末尾即可，不依赖任何外部镜像。

**`verify:version` 失败**：核对 tag 与 `pyproject.toml`，按正常版本流程修复，不默认重写已发布 tag。
本地先将 `TAG` 设为待校验的 tag，再运行同一检查：

```bash
uv run python scripts/check_version_tag.py "$TAG"
```

## 有意不做的事

- **不跑 `scripts/audit_sandbox_writable_set.py`** —— 它是诊断脚本，会真实写 `/tmp`、`/dev/shm` 等路径，不是测试。
- **不跑 integration 测试** —— 需要真实 provider 计费。注意这条目前**没有机制保障**：`verify:test` 跑的是裸 `uv run pytest -q`，`integration` marker 只在 `pyproject.toml` 里声明、当前没有任何测试使用它，所以"不跑"只是空真。一旦真的引入 integration 测试，必须同时给 `verify:test` 加上 `-m "not integration"`，并把它们限制在 protected branch/tag + protected variable 上，绝不能在 fork MR 的 pipeline 里跑（变量会泄露给 fork 作者）。
- **不用 cibuildwheel + docker-in-docker** —— 那需要 privileged runner。直接用 manylinux 镜像当 job image 效果相同，配置简单得多。

以下是留待主链路稳定后再考虑的加分项：GitLab 内置 Secret Detection 模板、把 `scripts/prompt_inventory.py` 做成 prompt token 预算的 informational job（对应 `doc/prompt_governance.md` 的 prompt regression policy）、覆盖率接入 MR widget。
