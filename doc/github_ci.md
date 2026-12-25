# GitHub Actions

工作流 [CI](../.github/workflows/ci.yml) 在 Ubuntu x86_64 上执行源码测试与打包，并在 Ubuntu、macOS、Windows 上验证一键安装。
GitHub 和 [GitLab](gitlab_ci.md) 独立触发，共用[版本机制](gitlab_ci.md#project-version)和
[wheel 构建约束](gitlab_ci.md#build-job-里三条不能改的约束)。

| 触发方式 | 验证 | 构建并验证 wheel | 创建 GitHub Release |
| --- | --- | --- | --- |
| Pull request 或推送到 `master` | 静态检查和全量测试 | 否 | 否 |
| Actions → CI → Run workflow | 静态检查和全量测试 | 是 | 否 |
| 推送标签 | 另查标签版本和发布说明 | 是 | 是 |

普通功能分支推送不触发。验证使用 Python 3.12 和锁定依赖，测试任务安装 Node.js 24、Host TypeScript 依赖、
tmux 和 screen。测试无需模型凭据。只有发布任务申请 `contents: write`，使用内置 `GITHUB_TOKEN`。

## 手动验证打包

修改打包配置、随包技能或角色时，在 **Run workflow** 选择待验证的仓库分支。
默认构建纯 Python wheel，勾选 `cython` 可额外验证 Linux x86_64 编译版。
验证通过后，从本次运行的 **Artifacts** 下载 `austere-wheel-pure` 和可选的 `austere-wheel-cython`，保留 7 天。
手动运行即使选中标签也不会发布。外部 fork 的分支可在该 fork 上运行工作流。

## 一键安装验证

通用包附件包括实际的 wheel、`austere.sha256` 和两个[安装脚本](../scripts/install.sh)（[PowerShell 版](../scripts/install.ps1)）。
清单一行包含 SHA-256 摘要与完整文件名。两者均来自同一可信发行源，校验可发现损坏，不能证明来源可信。
安装器缺少 uv 时使用 [uv 官方安装程序](https://docs.astral.sh/uv/getting-started/installation/)，再使用 uv 准备 Python 3.12 和工具环境。

`onboarding` 在三个平台以本次构建的附件为下载源，安装两次，再运行 [check_onboarding.py](../scripts/check_onboarding.py)。
macOS 和 Linux 用伪终端完成首次对话，Windows 用模拟输入验证向导和真实文件权限。三者都从新项目运行已安装的 CLI 和 Python SDK，连接本地模拟模型。发布前还需人工检查 Windows 原生控制台的隐藏输入。发布后在未登录环境验证最新 Release 的下载地址。

## 发布

1. 按[版本机制](gitlab_ci.md#project-version)确认版本、锁文件和标签。
   在对应的 `release_note/v<主版本>.<次版本>.0/` 下准备 `changelog.md`、`changelog.zh.md` 和 `user_guide.md`。
2. 默认发布纯 Python wheel。要额外发布编译版，在 **Settings → Secrets and variables → Actions → Variables**
   将仓库变量 `AUSTERE_BUILD_CYTHON` 设为 `1`。该变量持续影响后续标签，手动构建只看 `cython` 选项。
3. 将版本标签推送到 GitHub，例如 `git push origin v<version>`。发布前会核对远端标签是否仍指向本次构建的提交。
   核对通过后，发布任务将已验证的 wheel、安装脚本和清单附到 GitHub Release，并链接该标签下的三份发布文档。
   向 GitLab 发布需另行推送同一标签到 GitLab 远端。
