# GitHub Actions

工作流 [CI](../.github/workflows/ci.yml) 使用 GitHub 托管的 Ubuntu x86_64 runner。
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
默认构建纯 Python wheel，勾选 `cython` 可验证 Linux x86_64 编译版。
验证通过后，从本次运行的 **Artifacts** 下载 `austere-wheel`，保留 7 天。
手动运行即使选中标签也不会发布。外部 fork 的分支可在该 fork 上运行工作流。

## 发布

1. 按[版本机制](gitlab_ci.md#project-version)确认版本、锁文件和标签。
   在对应的 `release_note/v<主版本>.<次版本>.0/` 下准备 `changelog.md`、`changelog.zh.md` 和 `user_guide.md`。
2. 默认发布纯 Python wheel。要发布编译版，在 **Settings → Secrets and variables → Actions → Variables**
   将仓库变量 `AUSTERE_BUILD_CYTHON` 设为 `1`。该变量持续影响后续标签，手动构建只看 `cython` 选项。
3. 将版本标签推送到 GitHub，例如 `git push origin v<version>`。发布前会核对远端标签是否仍指向本次构建的提交。
   核对通过后，发布任务将已验证的 wheel 附到 GitHub Release，并链接该标签下的三份发布文档。
   向 GitLab 发布需另行推送同一标签到 GitLab 远端。
