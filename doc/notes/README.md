# Austere Notes

本目录收档**不是当前行为权威**的文档：构想、已完成的实施计划、一次性实验记录。
当前行为的权威清单在 `AGENTS.md` 的 References 一节，以及它指向的 `doc/` 顶层文档。
读这里的任何一份之前，先假定它可能落后于代码。

## 约定

- 文件名为 `<首次提交日>-<主题>.md`，日期是这份笔记成文的时间，不是归档时间。
- 每份笔记的正文首行记录 `创建` 与 `最后修改` 两个日期；只改交叉引用路径不算修改。

## 分类

- `proposed/`：还会回来看的构想与设计草案，尚未实施或只实施了一部分。
- `implemented/`：已经落地的实施计划与设计推导，留下来只为记录当时的决策与取舍；
  文中的路径、类名可能已随重构改名，以代码为准。
- `archived/`：一次性历史记录（实验、迁移过程），不指导未来工作。
- `rejected/`：明确否决的方案与否决理由。当前为空，需要时再建。

## 现有条目

| 文件 | 说明 |
|---|---|
| `proposed/2026-06-23-future_direction.md` | 分叉探索 / 品味驱动的 agent 模式。三个缺口（并行子 run 编排、两个判断 gate、经验契约 schema）至今未实现。 |
| `proposed/2026-06-27-eval.md` | Eval 体系的理念与推进路径。仓库中尚无任何 eval 实现，Phase 0 未启动。 |
| `proposed/2026-08-01-compact_strategy.md` | Compact 策略分析与改进路线。状态表中工具结果淘汰（microcompaction）已落地，另外四项未开始。 |
| `archived/2026-06-24-stage0_remote_bash.md` | 在 remote-bash 项目上做的 Stage 0 离线验证，是 `proposed/2026-06-23-future_direction.md` 的证据链。 |
| `implemented/2026-05-18-v2_direction.md` | runtime-first 的设计方向与 M0-M6 里程碑史，附当时的默认体验清单。 |
| `implemented/2026-06-20-austere_resource_architecture.md` | `austere://` 资源系统设计：capability 模型、URI 校验与四个 namespace 的 scope 规则。抽查与代码一致。 |
| `implemented/2026-07-07-sandbox_default_mode_plan.md` | sandbox 转日常默认模式的演进规划。主体已落地，仅 §6 #5（SDK/headless 默认、跨主机 resume）待办。 |
| `implemented/2026-07-24-subagent_design.md` | 子 agent 系统的设计推导与 v1 落地记录；§11 已自述不再是当前行为的权威。 |
