# GitLab CI/CD

本文说明 GitLab 的 [`.gitlab-ci.yml`](../.gitlab-ci.yml)、Runner 配置和发布流程。
GitHub 上的触发条件、手动构建和 Release 见 [GitHub Actions](github_ci.md)。两个平台共用本文的版本机制和 wheel 验证规则。

## 为什么需要这条流水线

源码测试通过不能代替发布物验证；执行耗时取决于机器、依赖和测试规模，不在本文冻结秒数。

真正的动机是**源码测试发现不了所有打包回归**：测试跑的是源码树，而发布物是安装后的 wheel；默认发布纯 Python wheel，显式启用 Cython 时发布平台编译 wheel。`setup.py` 的 `COMPILED_PATTERNS`、`__init__.py` 保留规则、`[tool.setuptools.package-data]` 里的内置 skill 和角色 Markdown，任何一条坏掉，**测试会全绿而 wheel 已经损坏**。

发布验证分为两层：`scripts/check_platform_wheel.py` 按模式检查产物结构：传 `--pure-python` 时要求文件名与 WHEEL 元数据均为 `py3-none-any`、`Root-Is-Purelib: true`、关键 `.py` 模块存在且不含原生二进制；不传时要求平台编译 wheel、扩展存在且主要编译源码不随包分发。两种模式都检查内置 skill 和角色数据文件、Host 的 Python 启动入口与 `protocol.ts` 完整，METADATA 恰好一份且不超过 6000 字节、没有混入内部术语和 key 名。`scripts/check_wheel_runtime.py` 在安装 wheel 的干净环境中实际调用对应模式的模块，覆盖模型选择、工具输出标题、详情视口与惰性分页、恢复参数解码、历史元数据归一化、角色加载及内置技能。Host 检查通过真实 stdio 子进程和本地模拟模型服务，验证会话打开、回合启动与结束、暂停后续跑、关闭与进程退出。后者用于捕获源码测试发现不了的 Cython 注解类型检查/转换差异，不能用 import 或 `--help` 冒烟替代。两层都进入发布流水线和本地默认构建。

编译与隔离安装比源码检查更昂贵，`build:wheel` **只在 tag 上自动跑**，MR 上手动触发。
因此**修改 setup.py、package-data 或随包技能/角色的 MR 必须手动运行 build:wheel**，否则回归可能到发布时才暴露。
这条流程要求目前不由 CI 自动强制；瞬态失败可重试同一 job，源码或版本问题需走正常修复/发布流程，不默认删除重推已发布 tag。

## 覆盖范围

CI 默认产出 **`py3-none-any` 纯 Python wheel**，不绑定构建 runner 的操作系统或 CPU 架构，仍要求 Python >=3.12。显式设置 CI/CD 变量 `AUSTERE_BUILD_CYTHON=1` 时，改为产出 **Linux x86_64 / CPython 3.12** 编译 wheel；macOS 与 Windows 编译 wheel 由对应平台上的 `uv run python scripts/build_wheel.py --cython` 产出。一次构建只发布所选模式的一份 wheel。

纯 Python wheel 包含 `.py` 实现源码。平台无关仅指 Austere 自身的 wheel，第三方依赖与部分运行功能仍有平台条件。当前保留 manylinux 构建镜像；纯 Python 分支不执行 `auditwheel repair`。

## 流水线结构

三个 stage，只在 MR、默认分支、tag 上触发（feature 分支裸 push 不跑，避免和 MR pipeline 双跑）。

| stage | job | 触发 | 作用 |
| --- | --- | --- | --- |
| verify | `verify:static` | 全部 | 版本格式与日期校验 + `ruff check` + `ruff format --check` + `uv lock --check` |
| verify | `verify:test` | 全部 | 全量 `pytest` |
| verify | `verify:version` | 仅 tag | tag 与 `[project].version` 一致性；对应发布说明目录存在 |
| build | `build:wheel` | tag 自动；MR 手动 | 默认纯 Python、可选 Cython wheel + 产物门禁 + 安装运行验证 |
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

启用 verify 前，还需按下一节准备测试镜像和缓存。

<a id="ci-test-image"></a>
## 测试镜像与依赖缓存

`verify:static` 和 `verify:test` 使用 `TEST_IMAGE`，默认值为
`$CI_REGISTRY_IMAGE/ci-test:py312-v1`。镜像定义在 [ci/Dockerfile](../ci/Dockerfile)，
包含 Python 3.12、uv 0.10.8、git、Debian trixie 提供的 Node.js/npm、tmux 和 screen。
系统包只在构建镜像时安装。每个 job 仍从当前 checkout 执行 `uv sync --frozen`；
测试 job 另行执行锁定依赖的 `npm ci`。镜像不包含项目源码、`.venv` 或 `node_modules`。

### 首次构建

**先准备镜像，再启用新的 CI 配置。** 以下命令在运行 job 容器的 Linux amd64 Docker
主机执行；如果 Runner 使用远程 Docker daemon，应在该 daemon 上构建或预拉取镜像。
无需先提交：把当前工作区的 `ci/Dockerfile` 复制到服务器同名路径即可。

已启用 GitLab Container Registry 时，从项目的 Container Registry 页面复制地址。
`AUSTERE_REGISTRY` 是主机名及可选端口；`AUSTERE_PROJECT_IMAGE` 是完整项目镜像路径。
下面两个示例值必须替换成实际地址。以同一个 Docker 用户完成登录、构建和推送：

```bash
AUSTERE_REGISTRY='registry.example.com'
AUSTERE_PROJECT_IMAGE='registry.example.com/wybiacx/austere'
AUSTERE_TEST_IMAGE="$AUSTERE_PROJECT_IMAGE/ci-test:py312-v1"
docker login "$AUSTERE_REGISTRY"
docker build --pull --platform linux/amd64 -t "$AUSTERE_TEST_IMAGE" - < ci/Dockerfile
docker run --rm "$AUSTERE_TEST_IMAGE" sh -ec 'python --version; uv --version; git --version; node --version; npm --version; tmux -V; screen --version'
docker push "$AUSTERE_TEST_IMAGE"
```

在 `docker login` 的交互提示中输入有 `read_registry` / `write_registry` 权限的凭据，
不要把凭据写入仓库或命令参数。`docker build` 从标准输入读取 Dockerfile，不传送项目
目录作为构建上下文。同项目 CI 使用 GitLab 提供的 Registry 凭据拉取默认路径的镜像。
若有多台 Runner，在各 Docker 主机预拉取该版本，或让它们在首次 job 中拉取。

**未启用 Registry、且只用一台专用 Runner 时**，可以直接构建本地镜像：

```bash
docker build --pull --platform linux/amd64 -t austere-ci-test:py312-v1 - < ci/Dockerfile
docker run --rm austere-ci-test:py312-v1 sh -ec 'python --version; uv --version; git --version; node --version; npm --version; tmux -V; screen --version'
```

随后在项目 Settings → CI/CD → Variables 中设置 `TEST_IMAGE=austere-ci-test:py312-v1`。
这个非敏感变量应适用于所有运行 verify 的分支与环境，不设为 Protected-only。
本地镜像不需要登录和推送；若将来增加 Runner，每台都必须有该镜像，或改用 Registry。

### Runner 配置

以下配置适用于只运行可信项目的专用 Runner。多租户 Runner 不应启用
`if-not-present`；应保留 `always` 并单独评估镜像仓库访问性能。

以下命令在**远程 Runner 服务器**执行。本文按以 root 运行的系统级 Runner 配置，
使用 `/etc/gitlab-runner/config.toml`。如果启动时指定了 `--config`，以该路径为准；
必须修改正在运行的 Runner 实际读取的文件。

备份并编辑配置：

```bash
sudo cp -a /etc/gitlab-runner/config.toml "/etc/gitlab-runner/config.toml.backup.$(date +%Y%m%d%H%M%S)"
sudoedit /etc/gitlab-runner/config.toml
```

在目标 Runner **已有的** `[runners.docker]` 段中合并：

```toml
pull_policy = "always"
allowed_pull_policies = ["always", "if-not-present"]
disable_cache = false
volumes = ["/cache"]
```

默认保留 `volumes = ["/cache"]`，其他已有挂载也应保留。这里的 `/cache` 是容器内路径，
不表示服务器的 `/cache` 目录。Runner 自动管理持久存储；未配置
`runners.docker.cache_dir` 时，默认使用 Docker volume，缓存可以跨 job 保留，
无需手动创建宿主缓存目录。自动管理的存储按项目、并发槽位和保护状态等条件隔离，
任务换到另一个槽位时可能需要重新建立缓存。详见
[GitLab 持久存储说明](https://docs.gitlab.com/runner/executors/docker/#persistent-storage)。

默认拉取策略仍为 `always`；两个 verify job
通过 `image.pull_policy` 单独选择 `if-not-present`。若管理员已配置拉取策略白名单，
必须允许它，否则 job 会在启动前失败。Runner 本身运行在容器中时，配置文件要改其
持久挂载的版本；缓存路径属于运行 job 容器的 Docker 主机。

保存后无需重启或重新注册。GitLab Runner 约每 3 秒检查配置变化，这里修改的
`[runners.docker]` 选项支持自动重载；后续启动的 job 使用新配置，正在运行的 job 不变。
前提是修改了该进程实际读取的文件。详见
[GitLab 配置重载说明](https://docs.gitlab.com/runner/configuration/advanced-configuration/)。

拉取策略配置见
[GitLab 镜像拉取策略](https://docs.gitlab.com/runner/executors/docker/#configure-how-runners-pull-images)。

#### 可选：固定目录挂载

如果同一台 Docker 主机上的任务经常因并发槽位切换而无法复用缓存，可以改用固定目录。
这是改善并发缓存复用的可选优化，不是启用缓存的前提。默认 `/cache` 已能满足需要时，
无需调整。

在运行 job 容器的远程 Docker 主机创建目录，并编辑 Runner 的有效配置：

```bash
sudo install -d -m 0755 /srv/gitlab-runner/cache
sudoedit /etc/gitlab-runner/config.toml
```

仅将目标 `[runners.docker]` 中的 `"/cache"` 项替换为以下挂载，保留其他已有挂载：

```toml
volumes = ["/srv/gitlab-runner/cache:/cache"]
```

这样同一台主机上的并发槽位可以访问同一处缓存，但仍需匹配项目、缓存 key 和保护范围。
使用其他目录时，`:/cache` 前面必须填写实际的宿主绝对路径。原 Docker volume 中的
缓存不会自动迁移到新目录，切换后首次运行可能重新下载依赖。
多台 Docker 主机不能靠这个本地目录共享缓存，需要另配分布式缓存，例如 S3。详见
[GitLab 并发缓存排错](https://docs.gitlab.com/ci/caching/#concurrent-runners-missing-local-cache)。

### 缓存与升级规则

- uv 缓存 key 为 `verify-uv-linux-amd64-py312-v1`，只保存 `.cache/uv`。
  项目日期版本修改 `uv.lock` 时仍可复用下载内容；实际依赖继续由锁文件决定。
  此 key 面向当前 Linux amd64 / Python 3.12 验证环境；切换平台、Python 或缓存格式时换代。
- npm 单独缓存 `.cache/npm`，key 跟随 `tests/host/typescript/package-lock.json`。
  `npm ci --prefer-offline` 优先使用缓存，缺少的内容仍会下载；不缓存 `node_modules`。
- 两种缓存均为默认的 `pull-push` 策略，设置 `when: always`，普通测试失败也保存缓存。
  强制终止、超时或 Runner 故障仍可能阻止保存。并行 job 不会等待另一个 job 写入缓存，
  首轮重复下载正常；GitLab 的 protected / non-protected 缓存隔离继续保留。
- 不缓存 `.venv`，每次重新同步环境。缓存只是加速手段，不应决定测试是否正确。
  不在 job 末尾执行 `uv cache prune --ci`，以保留下载的预编译 wheel；缓存空间不足时，
  在维护窗口清理并允许下一轮重新下载。
- 更新 Dockerfile、工具或基础镜像后，构建并发布**新标签**（例如 `py312-v2`），
  然后同步更新 `TEST_IMAGE`；不要覆盖已使用的标签。`if-not-present` 不会自动刷新
  同名镜像。基础镜像标签和 apt 仓库会变化，重建不保证字节一致；需要严格固定时使用镜像 digest。
- 此优化只替换 verify 环境。`build:wheel` 继续使用 manylinux 及独立构建缓存，
  保留原有解释器、auditwheel 和安装后验证要求。

### 验收

新配置提交并推送后，连续运行同一提交，检查本地测试镜像复用和缓存恢复日志。
在上一轮成功保存缓存、且主机、缓存存储范围及 key 一致时，后续运行应恢复缓存，
大部分 Python/npm 依赖无需重新下载。默认 `/cache` 按并发槽位隔离，不能仅凭第二次
运行未命中缓存就判断配置失效。verify job 不再执行 `apt-get` 或安装 uv。
首次运行、依赖变动或缓存被清理时仍会下载。比较 job 各阶段耗时，并确认 pytest
结果和能力相关 skip；缓存命中不能代替测试通过。当前 Debian Node.js 若低于 22.6，
直接运行 TypeScript 的用例仍按既有规则跳过，严格类型检查仍必须通过。

## 日常使用

**开 MR**：无需任何操作，verify 自动跑。改了打包相关文件时，在 pipeline 页面手动点一次 `build:wheel`；它产出的 wheel 作为 artifact 保留一周，可直接下载安装验证。

**发版**：

1. 按[版本机制](#project-version)更新版本，并同步 `uv.lock`
2. 编写 `release_note/v<aaa>.<bbb>.0/` 下的 `changelog.md`、`changelog.zh.md` 与 `user_guide.md`
3. 完成提交前检查，提交并合入默认分支
4. 创建版本标签并推送到 GitLab 远端，例如 `git tag v<version> && git push local-gitlab v<version>`（按实际远端名替换）。

tag pipeline 会先校验版本号与发布说明，再编译、上传、建 Release。版本号写错或缺少发布说明时，
`verify:version` 会在**编译开始之前**就失败。Release 描述附带指向该 tag 下发布说明的链接。

CI **不需要任何 API key**：没有测试依赖真实 provider，git 相关测试自带 repo-local 的 `user.email` / `user.name`（见 `tests/helpers/git_tools.py`），镜像里有 `git` 二进制即可。

`verify:test` 使用[预装工具的测试镜像](#ci-test-image)，并安装锁定的 Host TypeScript 测试依赖，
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
发布说明目录只取前两段，命名为 `release_note/v<aaa>.<bbb>.0/`，例如 `v0.9.261017` 对应 `release_note/v0.9.0/`。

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

<a id="build-job-里三条不能改的约束"></a>
## build job 里的约束

前两条适用于 Cython 编译分支；默认纯 Python 构建不需要平台标签修复。两种模式都保留动态产物文件名。

**一、编译时必须锁死镜像自带的解释器。** job 里设了 `UV_PYTHON=/opt/python/cp312-cp312/bin/python` 并传 `--no-python-downloads`。不这么做的话 uv 会下载自己托管的可移植 Python，编译出的扩展将失去 manylinux 兼容性，装到 Ubuntu 22.04 上会因 glibc 不匹配而失败。manylinux_2_28 镜像的 glibc 是 2.28，Ubuntu 22.04 是 2.35，向下兼容成立。

**二、编译分支的 `auditwheel repair` 不能省，纯 Python 分支不执行它。** `uv build` 产出的 wheel 标签是 `linux_x86_64`，pip 不会从索引安装这种标签的 wheel。repair 会把它重写成 manylinux 标签。

**三、wheel 文件名不可硬编码。** repair 可产出多标签文件名，例如下面的历史形状（不是当前版本承诺）：

```
austere-0.6.0-cp312-cp312-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl
```

所以 `release:upload` 用 `basename` 动态取名，再通过 dotenv 把 `WHEEL_NAME` / `WHEEL_URL` 传给 `release:create` —— `release:` 关键字读不到 script 里的 shell 变量，这是必须拆成两个 job 的原因。发布说明链接前缀 `RELEASE_NOTES_URL` 也经同一 dotenv 传递。

<a id="本地验证编译后的运行行为"></a>
## 本地构建与安装后运行验证

```bash
# 默认生成 py3-none-any wheel，并执行内容和安装后运行检查
uv run python scripts/build_wheel.py

# 显式启用 Cython，生成当前平台及 Python ABI 对应的编译 wheel
uv run python scripts/build_wheel.py --cython
```

本地 helper 以 `--cython` 为准：不传时明确设置构建子进程的 `AUSTERE_BUILD_CYTHON=0`，传入时设为 `1`，不受父环境残留开关影响。底层仍支持 `AUSTERE_BUILD_CYTHON=1 uv build --wheel`；不设置该环境变量时，裸 `uv build --wheel` 不编译，但裸命令不执行项目的内容及安装后运行检查。

当前仍保留 `Cython>=3,<3.3` 构建依赖：纯 Python 模式不执行 Cython/C 编译，不要求 C 编译器，但隔离构建环境仍安装 Cython。默认模式会分发 `.py` 源码。

`uv run python scripts/build_wheel.py` 在独立临时目录构建本次 wheel，按模式检查内容后，用相同 Python 创建干净临时环境，安装该 wheel 及运行依赖，再以 `-I` 执行对应模式的运行检查（默认附加 `--pure-python`）。全部通过才将产物放入 `dist` 或 `--out-dir`；任一步失败则命令失败并清理临时环境，不替换开发环境或现有 `uv tool` 安装。依赖安装可能需要联网并增加构建时间。`--skip-check` 只跳过包内容检查，运行时检查仍会执行。

也可以单独复查已有编译产物。例如在 Linux/macOS 上，`WHEEL_PATH` 应指向待检查的编译 wheel，`SMOKE_DIR` 应为新建的临时环境目录，并使用与 wheel ABI 匹配的 Python（纯 Python 产物需在下面的运行检查命令末尾追加 `--pure-python`）：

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

角色检查还会从安装包读取 `security`、`intelligence` 正文并验证 framework contract，解析只含内置 `prompts.active` 的临时配置，以及调用安装包的 CLI `--list-prompts`。CLI 检查注入临时配置，不读取真实用户配置或 `.env`，不初始化模型或会话。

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

**manylinux 镜像拉不动/很慢**：在 runner 主机预热 `docker pull`，或给 docker 配 registry mirror。
已有镜像层可以复用，但 `always` 仍会访问仓库；不要把预热理解为完全离线运行。

**verify 镜像不存在或拉取策略被拒绝**：先按[测试镜像说明](#ci-test-image)构建镜像，
核对 `TEST_IMAGE` 与 Runner 的 `allowed_pull_policies`；未启用 Registry 时需设置本地镜像覆盖。

**每次都重新下载依赖**：检查上一轮末尾是否成功保存 cache、当前 key 是否一致、
`/cache` 是否持久挂载，以及 job 是否换到其他主机或缓存隔离范围。
`No URL provided` 只表示未配置远端缓存；单机仍可使用本地缓存。
源码清理阶段的 `Removing .cache/` 发生在恢复 cache 之前，不代表归档缓存被删除。

**pip 安装依赖慢**：`.gitlab-ci.yml` 顶部 `variables` 里预留了注释掉的 `PIP_INDEX_URL` / `UV_DEFAULT_INDEX`，取消注释换成国内源即可。

**`release-cli` 镜像拉不到**：`.gitlab-ci.yml` 末尾注释里给了等价的纯 curl 写法（直接调 Releases API）。删掉 `release:create`，把那段追加到 `release:upload` 的 script 末尾即可，不依赖任何外部镜像。

**`verify:version` 失败**：核对 tag 与 `pyproject.toml`，以及 `missing release_note/...` 提示的发布说明文件，按正常版本流程修复，不默认重写已发布 tag。
本地先将 `TAG` 设为待校验的 tag，再运行同一检查：

```bash
uv run python scripts/check_version_tag.py "$TAG"
```

## 有意不做的事

- **不跑 `scripts/audit_sandbox_writable_set.py`** —— 它是诊断脚本，会真实写 `/tmp`、`/dev/shm` 等路径，不是测试。
- **不跑 `scripts/safety_review_eval.py`** —— 它调用真实 reviewer 模型并计费，用于改动 safety review 提示词前后手动对比，见 [审批与安全审查](agent_reference.md#approval)。
- **不跑 integration 测试** —— 需要真实 provider 计费。注意这条目前**没有机制保障**：`verify:test` 跑的是裸 `uv run pytest -q`，`integration` marker 只在 `pyproject.toml` 里声明、当前没有任何测试使用它，所以"不跑"只是空真。一旦真的引入 integration 测试，必须同时给 `verify:test` 加上 `-m "not integration"`，并把它们限制在 protected branch/tag + protected variable 上，绝不能在 fork MR 的 pipeline 里跑（变量会泄露给 fork 作者）。
- **不用 cibuildwheel + docker-in-docker** —— 那需要 privileged runner。直接用 manylinux 镜像当 job image 效果相同，配置简单得多。

以下是留待主链路稳定后再考虑的加分项：GitLab 内置 Secret Detection 模板、把 `scripts/prompt_inventory.py` 做成 prompt token 预算的 informational job（对应 `doc/prompt_governance.md` 的 prompt regression policy）、覆盖率接入 MR widget。
