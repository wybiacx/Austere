# GitLab CI/CD

`.gitlab-ci.yml` 是仓库唯一生效的流水线定义。本文说明它为什么这么设计、首次接入需要做什么、以及日常怎么用它发版。

## 为什么需要这条流水线

不是为了"跑测试" —— 全量 `uv run pytest` 只要 30 秒，本地随时能跑。

真正的动机是**打包回归本地测不出来**：测试跑的是源码树，而发布物是 Cython 平台 wheel。`setup.py` 的 `COMPILED_PATTERNS`、`__init__.py` 保留规则、`[tool.setuptools.package-data]` 里的内置 skill 和角色 Markdown，任何一条坏掉，**测试会全绿而 wheel 已经损坏**。

发布验证分为两层：`scripts/check_platform_wheel.py` 检查产物结构，包括 wheel 不是 `py3-none-any`、编译扩展存在且源码没有泄露、内置 skill 和角色数据文件完整、METADATA 恰好一份且不超过 6000 字节、没有混入内部术语和 key 名；`scripts/check_wheel_runtime.py` 在安装 wheel 的干净环境中实际调用编译模块，覆盖模型选择、工具输出标题、详情视口与惰性分页、恢复参数解码、历史元数据归一化、角色加载及内置技能。后者用于捕获源码测试发现不了的 Cython 注解类型检查/转换差异，不能用 import 或 `--help` 冒烟替代。两层都进入发布流水线和本地默认构建。

编译一次要 3–8 分钟，所以 `build:wheel` **只在 tag 上自动跑**，MR 上是一个手动按钮。代价是明确的：打包回归默认要到发 tag 时才暴露，而那时 tag 已经推出去了，`verify:version` 又强制 tag 与 `pyproject.toml` 版本一致，没有原地重试的余地 —— 只能删 tag 重推或 bump 版本重打。因此**改动打包相关文件的 MR（`setup.py`、`pyproject.toml` 的 `[tool.setuptools.package-data]`、新增内置 skill 或角色数据文件）必须手动点一次 `build:wheel`**。这条约束靠人守，CI 不强制。

## 覆盖范围

CI 只产出 **Linux x86_64** wheel。macOS 与 Windows wheel 仍由本地 `uv run python scripts/build_wheel.py` 产出 —— 这是 runner 平台决定的，不是设计取舍。

## 流水线结构

三个 stage，只在 MR、默认分支、tag 上触发（feature 分支裸 push 不跑，避免和 MR pipeline 双跑）。

| stage | job | 触发 | 作用 |
| --- | --- | --- | --- |
| verify | `verify:static` | 全部 | `ruff check` + `ruff format --check` + `uv lock --check` |
| verify | `verify:test` | 全部 | 全量 `pytest` |
| verify | `verify:version` | 仅 tag | tag 与 `[project].version` 一致性 |
| build | `build:wheel` | tag 自动；MR 手动 | Cython wheel + 产物门禁 + 安装冒烟 |
| release | `release:upload` | 仅 tag | wheel 上传 generic package registry |
| release | `release:create` | 仅 tag | 建 GitLab Release 并挂下载链接 |

verify 阶段是秒级的，build 阶段要编译约 200 个模块（`austere/` 下 237 个 `.py` 扣掉保持纯 Python 的 `__init__.py` 等），预计 3–8 分钟。所以 MR 与默认分支的 pipeline 默认只有 verify，秒级反馈；build 只有 tag 才自动跑。

MR 上手动触发的 `build:wheel` 与 tag 上自动跑的是**同一个 job、完全相同的构建路径**，所以手动验证过的 MR 不会出现"MR 绿了但发版挂了"。未点的手动 job 带 `allow_failure: true`，不会把 MR pipeline 卡在 blocked 状态。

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

1. 改 `pyproject.toml` 的 `[project].version`
2. 提交并合入默认分支
3. `git tag v<version> && git push origin v<version>`

tag pipeline 会先校验版本号，再编译、上传、建 Release。版本号写错时 `verify:version` 会在**编译开始之前**就失败，不浪费 8 分钟。

CI **不需要任何 API key**：没有测试依赖真实 provider，git 相关测试自带 repo-local 的 `user.email` / `user.name`（见 `tests/helpers/git_tools.py`），镜像里有 `git` 二进制即可。

`verify:test` 安装 Node.js，执行导出 HTML 阅读器的 JavaScript 交互回归（最小 DOM 测试环境，无 npm 依赖）。
本地未安装 Node.js 时，这组测试会明确跳过；Node.js 只用于测试，研究技能本身仍只依赖 Python 标准库。

## build job 里三条不能改的约束

**一、必须锁死镜像自带的解释器。** job 里设了 `UV_PYTHON=/opt/python/cp312-cp312/bin/python` 并传 `--no-python-downloads`。不这么做的话 uv 会下载自己托管的可移植 Python，编译出的扩展将失去 manylinux 兼容性，装到 Ubuntu 22.04 上会因 glibc 不匹配而失败。manylinux_2_28 镜像的 glibc 是 2.28，Ubuntu 22.04 是 2.35，向下兼容成立。

**二、`auditwheel repair` 不能省。** `uv build` 产出的 wheel 标签是 `linux_x86_64`，pip 不会从索引安装这种标签的 wheel。repair 会把它重写成 manylinux 标签。

**三、wheel 文件名不可硬编码。** repair 产出的是**多标签**文件名：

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

`-I` 排除当前目录、`PYTHONPATH` 和用户 site-packages 的干扰；脚本还会验证目标模块实际来自 `.so`/`.pyd`，误用源码时明确失败。检查使用内存配置及临时 settings 文件，不需要 API key，不读取用户 `setting.json`，不调用模型服务，也不启动交互 REPL。它覆盖非空/空 provider 配置、候选过滤与初始选择保留，以及工具输出的最新行数文案、失败状态和附加说明。详情视口检查使用真实 `DetailRows`，验证首次返回、缓存命中、展开/折叠和仅渲染可见页；恢复检查验证对象及非对象 JSON 的解码与参数匹配；元数据检查覆盖普通字符串、字符串子类和 `StrEnum` 的归一化。这些无头检查不替代安装包的实际终端按键演练。

角色检查还会从安装包读取 `security`、`intelligence` 正文并验证 framework contract，解析只含内置 `prompts.active` 的临时配置，以及调用编译后的 CLI `--list-prompts`。CLI 检查注入临时配置，不读取真实用户配置或 `.env`，不初始化模型或会话。

研究图检查通过 ToolExecutor 验证技能 URI 读取，再复制技能到临时目录，以隔离且不加载 site-packages
的 Python 执行独立脚本，覆盖建图、字段修改、校验和 JSON/Markdown/Mermaid/HTML 渲染。
内容检查要求参考文档、脚本及阅读器资源完整；仅技能 scripts 目录的 Python 源码豁免编译和泄漏检查。

## 排错

**manylinux 镜像拉不动/很慢**：在 runner 主机预热 `docker pull`，或给 docker 配 registry mirror。拉过一次之后走本地缓存。

**pip 安装依赖慢**：`.gitlab-ci.yml` 顶部 `variables` 里预留了注释掉的 `PIP_INDEX_URL` / `UV_DEFAULT_INDEX`，取消注释换成国内源即可。

**`release-cli` 镜像拉不到**：`.gitlab-ci.yml` 末尾注释里给了等价的纯 curl 写法（直接调 Releases API）。删掉 `release:create`，把那段追加到 `release:upload` 的 script 末尾即可，不依赖任何外部镜像。

**`verify:version` 失败**：tag 与 `pyproject.toml` 的版本不一致。要么提 version 再重新打 tag，要么按报错提示重命名 tag。校验逻辑在 `scripts/check_version_tag.py`，本地可直接跑：

```bash
uv run python scripts/check_version_tag.py v0.6.0
```

## 有意不做的事

- **不跑 `scripts/audit_sandbox_writable_set.py`** —— 它是诊断脚本，会真实写 `/tmp`、`/dev/shm` 等路径，不是测试。
- **不跑 integration 测试** —— 需要真实 provider 计费。注意这条目前**没有机制保障**：`verify:test` 跑的是裸 `uv run pytest -q`，`integration` marker 只在 `pyproject.toml` 里声明、当前没有任何测试使用它，所以"不跑"只是空真。一旦真的引入 integration 测试，必须同时给 `verify:test` 加上 `-m "not integration"`，并把它们限制在 protected branch/tag + protected variable 上，绝不能在 fork MR 的 pipeline 里跑（变量会泄露给 fork 作者）。
- **不用 cibuildwheel + docker-in-docker** —— 那需要 privileged runner。直接用 manylinux 镜像当 job image 效果相同，配置简单得多。

以下是留待主链路稳定后再考虑的加分项：GitLab 内置 Secret Detection 模板、把 `scripts/prompt_inventory.py` 做成 prompt token 预算的 informational job（对应 `doc/prompt_governance.md` 的 prompt regression policy）、覆盖率接入 MR widget。
