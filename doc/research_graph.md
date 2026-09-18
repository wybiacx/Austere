# 研究图技能

研究图是内置 research-graph skill 的可选能力，不是 Austere 会话运行时工具。
intelligence 在复杂调查时加载技能；简单事实查询使用证据清单。
脚本要求 Python 3.12+，只依赖标准库，整个技能目录可以复制到未安装 Austere 的环境中使用。

## 资源与执行

skill 工具返回正文与附属资源 URI。用 read_file 读取
`austere://skills/research-graph/references/model.md` 等资源。
URI 通过同一 SkillRegistry 解析生效技能，沿用项目 > 全局 > 内置优先级；
缺文件不回退混用另一版本。文件读取、元数据和指定技能目录列举为只读能力；
拒绝目录穿越、非法 URI 和逃逸符号链接。技能枚举继续使用 /skill。

脚本执行使用加载结果中的真实路径和 Python 解释器路径，不能把资源 URI 传给 Python。
命令通过已有 bash/shell 执行，继续遵守审批与沙箱。读取脚本不会自动运行它。
普通绝对路径仍受原有工作区范围策略约束；资源 URI 没有放宽任意文件访问。
/skill reload 后正文与资源映射共同跟随 registry；不提供独立 CLI 调度层。

## 唯一数据源

默认根目录为当前 shell 工作区的 `.austere/research/`，全局参数 --root 可以覆盖。
每张图保存在 `<root>/<graph-id>.json`，使用 schema_version: 1；
包括元数据、实体/事件/判断、来源、摘录证据、关系、联合推断、问题及修订记录。
没有会话状态副本、后台同步或图数据库。未知格式拒绝处理，保留文件。
单图校验大小上限 8 MiB。

关系含先于、导致、促成、支持、反驳和涉及。顺序、因果事件及支持依赖不得成环；
联合前提共同支撑结论。每个判断与关系的核验状态独立，程序校验结构而非事实真实性。
同源来源分组不等于自动计算可信度。

## 操作契约

入口为 skill 的 scripts/research.py，逐级 --help 提供命令说明。

- graph create/list/summary/patch：研究目录、摘要及元数据操作。
- node/source/evidence/relation/inference/question 的 get/list/add/patch/retire：
  读取原始记录、分页、新增、局部修改与撤回。展示节点不是可写原始记录。
- review：重新核验后显式清除待复核标记。
- query chain/evidence/gaps：相邻完整论据、指定对象证据、争议与缺口。
  evidence 默认只取直接证据，允许查阅撤回对象的历史证据；--transitive 才追溯前提，
  遇到撤回对象停止，跳过已撤回的关系和联合推断，保留其他有效路径；来源限定为本页证据的来源。
- history：最新修订优先的分页记录；不提供历史快照恢复。
- batch：小操作数组，同批引用允许，统一校验后作为一次修订提交。
- validate/import/render：只读校验、显式导入规范图、生成离线报告。

修改必须有 --expected-revision 和 --reason。add 拒绝已有 ID；patch 使用 set/unset，
遗漏字段保持不变，数组整体替换。id/kind 不可改，needs_review 等状态由专用操作管理。
retire 保留记录，不复用 ID；变更前后的依赖共同传播复核标记，不自动推翻判断。
修改结果包含版本、变更对象和待复核 ID；空更新不生成版本。读操作默认每页 20，上限 100，
提供 total 和 next_offset。复杂输入使用 --input 文件或 --input -，不在 shell 参数堆叠整图。
成功为紧凑 JSON，错误在 stderr 给出 code/message 及可用对象定位，返回非零退出码。

## 文件可靠性与会话关系

写入在操作系统文件锁下重新读取版本，复制候选并校验，通过同目录临时文件原子替换。
图内容和历史一起提交；校验、版本冲突或替换失败不会部分修改原图。
锁由操作系统随进程结束释放；残留 .lock 文件本身不代表占用。
原子替换前取消不改变原图；替换后响应丢失可能已经提交，应读取版本确认，不能盲目重试。

文件跨会话保存，但不随会话 /rollback 回退，内存会话使用脚本也会产生这些显式文件。
脚本写入不是第一方 write_file/update_file 的逐文件回滚记录。
旧会话中的 research 字段保留原数据，不再用它恢复或维护图；不提供会话迁移入口。
既有 HTML/JSON 文件不删除。已有规范 JSON 可以 import，保留 ID/history，拒绝覆盖同 ID 图。

## 阅读与报告

render 支持 JSON、Markdown、Mermaid、HTML，要求显式 --output，默认拒绝覆盖，允许 --overwrite。
输出必须位于规范研究目录之外，避免覆盖权威图。JSON 总是完整图，拒绝 view/focus。
其他格式支持 timeline/causal/reasoning（默认 reasoning）及聚焦：
HTML 保留全图且只设置初始视图，Markdown/Mermaid 采用对应语义投影。
不支持的参数组合报错，不静默切换视图。生成报告不会打开浏览器。

HTML 是只读离线快照，保留搜索、状态/关系筛选、邻域、缩放、适应画布和证据侧栏；
联合推断以汇合节点显示，保留并标注已撤回的必要前提，不暗示剩余前提已足够；
汇合标签表达全部前提成立的要求，不断言前提已经成立。联合推断本身撤回后不再展示其链条。
HTML 在邻域裁剪、展开、搜索和筛选后，将仍显示的联合推断作为整体保留：
全部前提、结论和连接均可见，必要上下文可以超出邻域和筛选条件；不额外展开这些端点的其他论据。
用户文本通过 textContent 呈现，内嵌 JSON 转义，
CSP 禁止联网和远程资源，仅 HTTP(S) 出处提供主动点击链接。
脚本、终端查询与阅读器使用同一图语义，不把布局当成新的判断。

## 发布与验证

内置 skill 的脚本、辅助 Python 文件和阅读器资产均作为资源发布；
仅 builtin/<skill>/scripts 下的 Python 源码从 Cython 编译和源码泄漏检查中排除，
其他 runtime 模块仍保持原有编译策略。
wheel 验证覆盖 URI 经 ToolExecutor 读取、复制技能后使用隔离解释器运行、
字段修改保留、版本校验及四种报告渲染。真实模型不是默认测试依赖。
上下文成本使用 prompt_inventory 和 TiktokenCounter 现测；专用研究工具 schema 与 Guidance 已移除。

2026-09-18 的 cl100k_base 本地估算（不等于提供商计费）：intelligence 正文 1162 tokens，
SKILL.md 原文 897，model/examples/reading 参考分别为 920/382/353。
2026-09-19 补充撤回路径与联合前提的阅读规则后，reading 参考为 415 tokens；常驻角色与技能入口未改动。
本机加载技能正文及完整资源清单约 1777 tokens，随实际安装路径变化；研究专用 schema/Guidance 为 0。
`uv run python scripts/prompt_inventory.py --prompt-file austere/core/prompts/builtin/intelligence.md`
在当前工作区得到 react 8914、custom 8209、explorer 5180、compact 842、plan_reminder 272；
组装值含框架及项目指令，不含按需技能正文，后续改动应重新测量。
