# Sandbox 转日常默认模式 —— 演进规划(草案，待 review）

> 状态：**草案，待 review**。本文档只记录方向与取舍，不含已排期的实施承诺。
> 认可后再逐项拆实施计划。

## 1. 背景与目标

当前 `--tool-mode` 默认 `host`，`sandbox` 是可选的强隔离模式。产品方向变更：
**sandbox 将转为 Linux / macOS 上的日常默认模式**（Windows 无 OS 沙箱后端，维持 host）。

这个前提翻转会改变一系列此前"可选强隔离"定位下成立的裁决。核心连锁：

- 日常默认模式 = 用户每天的开发流（`pip install` / `npm install` / `git clone|push` /
  `curl` API / 跑测试 / build）都在沙箱里跑 → **纯禁网直接让默认模式开箱不可用**。
- 默认模式必须在真实环境都能起来，尤其容器（CI / devcontainer / K8s）→
  bwrap 在这些环境失败率高，**默认模式不能 fail-closed 让工具开箱报错**。
- 审批模型确认走**混合模式**（见 §3）→ 沙箱成为主防线，网络边界必须硬，
  seccomp 的纵深价值回升。

## 2. 现状基线（已完成）

Step 1 沙箱 = **文件系统写入隔离 + 命令审批，网络不隔离**。

- OS 沙箱后端：macOS Seatbelt（`sandbox-exec` + 生成 SBPL），Linux bubblewrap。
  全盘可读、写限 workspace 根 + 每次调用 runtime 目录 + `/tmp`（大量程序硬编码
  `/tmp` 不走 TMPDIR，放开写以保日常可用；与全盘可读同级的隔离让步）。
- **网络不隔离**（关键决策，见下）：Seatbelt 用 `(allow default)` 不加 network 规则；
  bwrap 不用 `--unshare-net`，共享宿主网络栈。宿主 127.0.0.1 服务与外部主机都可达。
- 后端探测走真实 `wrap_command` 输出（探测与执行路径不分叉）。
- fail-closed：无可用后端时 `configure(mode="sandbox")` 报错；`bash()` 入口兜底
  拒绝无后端的沙箱执行。
- filesystem 工具 sandbox 与 host 统一为 workspace 作用域。
- 扩展接缝：`SandboxBackend`（`available`/`wrap_command`/`preexec`）+
  `SandboxSpec`（`writable_roots`；网络字段留待 Step 2）+ 平台条件化 `_BACKEND_ORDER`。

### 为什么 Step 1 不隔离网络（决策记录）

coding agent 必须能访问宿主上已运行的 127.0.0.1 服务（dev server、DB、mock、代理）
来调试——这是基本功能，优先级高于"禁外部网络"。而"禁外部 + 宿主 loopback 可达"在
Linux 上没有廉价实现：

- macOS Seatbelt 按地址过滤、共享宿主网络栈，能精确表达"仅 loopback"——但那是它
  独有的能力。
- Linux `--unshare-net` 建**独立 netns**，loopback 被隔进沙箱自己的 netns，够不到
  宿主服务（也够不到另一个沙箱进程/后台命令的 loopback）。bwrap 的 `loopback_setup()`
  只在该 netns 内拉起 `lo`，不解决跨 netns 问题。
- seccomp-BPF **读不了 `connect` 的 `sockaddr` 指针内容**，无法按 IP 区分 loopback/
  外部；Landlock（ABI≥4）只能限**端口**不能限 IP。所以 Linux 想"宿主 loopback 可达 +
  禁外部"只能上 veth+NAT+防火墙或用户态代理——都是 Step 2 级别。

因此 Step 1 决定：**两平台都不隔离网络**（Linux 去 `--unshare-net`，macOS 去
`deny network*`），网络隔离作为完整能力整体归 Step 2 用 allowlist 做对。附带简化：
移除了 bwrap 的 `/run` `/var/run` tmpfs 遮蔽（那是为 `--unshare-net` 防 unix-socket
绕过配套的）、Seatbelt 的 loopback 拆分规则、以及沙箱 env 对 `SSH_AUTH_SOCK`/`DISPLAY`
的剥离（理由是防禁网绕过，已不成立；且 agent 需要 ssh-agent 做 git push）。

**代价**：Step 1 沙箱在网络维度是透明的（能联外网、能连宿主任何 loopback 服务，含
localhost 代理）。与 host 模式一致，靠命令审批兜底。这也是为什么网络隔离是 Step 2 的
正题。

**基线足以支撑"可选强隔离"定位，但不足以支撑"日常默认模式"** —— 差在网络、
容器可用性、审批体验三处。

## 3. 目标形态：混合审批 + 默认沙箱

审批模型确定为 **混合模式（沙箱内自动 + 出界才审批）**：

- 沙箱内命令（写 workspace 内、网络在 allowlist 内）**免审批自动跑**。
- 只有**出界**操作（写 workspace 外、访问 allowlist 外的网络）才弹人工审批。
- 与 `doc/reduce_approval/phase3` 里"接入 Seatbelt 后 `fs_auto_safety` 演进为
  沙箱内自动 + LLM 仅裁决出界请求"的设想一致。

这让 OS 沙箱从"限制爆炸半径的可选层"升级为"免打断自动执行的主边界"。防御强度
因此整体压在沙箱上，网络 allowlist 与容器可用性从"增强项"变为"刚需"。

## 4. 工作项

按优先级排列。每项标注动机、难度、依赖、实现草图、开放问题。

### P0 — 混合审批模型（主线，串起其余各项）

**动机**：默认沙箱模式的价值兑现点。没有它，默认沙箱只是"默认多一层隔离"，
不改变逐命令审批的重体验。

**难度**：中高。真正的难点不在"沙箱内自动批准"（那是 `PolicySet` /
`approval_mode` 的扩展），而在**"出界"如何界定与转审批**。

**依赖**：现有 `PolicySet.approval_mode`（`manual`/`fs_auto`/`fs_auto_safety`/`auto`）、
`fs_auto_safety` 的 `CommandSafetyReviewer`、OS 沙箱运行时拦截能力。

**实现草图 / 开放设计点**：shell 命令能写任意路径、连任意地址，**执行前难以静态
判断是否出界**（这正是当初移除 execution workspace path guard 的原因）。因此"出界
才审批"至少有三条候选路径，需 review 拍板：

- **A. 出界直接失败 + agent 自适应**：沙箱拦截出界操作 → 命令失败 → agent 改用
  workspace 内路径或显式请求提权。最简单，无新审批 UX；代价是 agent 撞墙后要自愈。
- **B. 静态预判 + escalation 工具**：预分析命令，疑似出界则走审批或提供一个显式
  "提权重跑"工具。UX 好但静态分析不可靠（Austere 已放弃 path guard 正因如此）。
- **C. 失败后 LLM 裁决重跑**（类 Claude Code `dangerouslyDisableSandbox`）：沙箱内
  先跑，因沙箱拒绝而失败时，LLM safety review 裁决是否以放宽模式重跑并弹审批。
  与 `fs_auto_safety` 现有链路最契合。

**倾向**：C 与现有 `fs_auto_safety` + `CommandSafetyReviewer` 最连续，但需要沙箱
把"因越界失败"与"普通失败"区分开（退出码 / stderr 特征），这本身是个子问题。

### P1 — 网络 allowlist

**动机**：Step 1 网络完全透明（能联外网）。要把外部网络收回成"域名白名单"，同时
**保住宿主 127.0.0.1 服务可达**（Step 1 换来的 coding 刚需，不能倒退）。

**难度**：**高**。别被"加个 backend"骗了——这是一个独立网络子系统，不是接缝内的
小改。而且硬约束是"宿主 loopback 可达 + 外部按 allowlist"，Linux 尤其棘手。

**依赖**：`SandboxSpec` 加网络策略字段（域名 allowlist）；proxy 组件；两平台不同的
流量出口机制。

**实现草图**：
- Proxy：HTTP CONNECT + 按 **SNI/目标域名**过滤（HTTPS 不解密，只看域名放行），
  跑在 loopback 上。
- macOS：Seatbelt 天然共享宿主网络栈，宿主 loopback 已可达；把外部收回只需
  `(deny network*)` + 允许连 proxy 的 localhost port，其余走 proxy。相对简单。
- Linux：**不能退回 `--unshare-net`**（会切断宿主 loopback）。要"宿主 loopback 可达 +
  外部按 allowlist"，选项是 veth+NAT+防火墙（DROP 非 loopback、非 proxy）或用户态代理
  拦截。这是 Linux 侧的主要成本。
- 环境：设 `HTTP_PROXY`/`HTTPS_PROXY`，处理 DNS、以及不尊重 proxy 的工具/直连 IP 的绕过。
- 默认 allowlist：pypi / npm / github / ... + 用户可配。

**开放问题**：
- Linux 上"宿主 loopback + 外部 allowlist"的具体机制（veth+防火墙 vs 用户态代理 vs
  seccomp-unotify）。
- 绕过面：不尊重 `HTTP_PROXY` 的工具、DNS 泄露、直连 IP —— allowlist 的强度上限。
- 混合审批下"出界网络"（allowlist 外的目标）如何转审批（与 P0 衔接）。

### P2 — Landlock 降级

**动机**：默认模式必须在容器里能起来。bwrap 在 K8s pod / Docker 因 userns 或
`/proc` 挂载被拦而失败时，默认模式不能开箱报错。Landlock 作为 fallback 让沙箱在
这些环境降级可用（哪怕文件隔离弱一点）。

**难度**：中低。核心是 ctypes 调三个 syscall（`landlock_create_ruleset` /
`add_rule` / `restrict_self`），塞进**已预留**的 `SandboxBackend.preexec(spec)`。
**无第三方依赖**（纯 ctypes，契合 Cython 平台 wheel 约束）。

**依赖**：内核 ≥5.13（文件）；ABI ≥4 / 内核 ≥6.7（网络 TCP）。preexec 接线**已完成**：
posix.py 前台/后台的 `preexec_fn` 都已通过 `_sandbox_preexec(spec)` 调用
`_SANDBOX_BACKEND.preexec(spec)`（wrapper 后端为 no-op）。所以 Landlock 后端只需实现
`preexec` 即可生效，门面无需再改。

**实现草图**：
- `LandlockBackend`：`preexec` 里 landlock 限只 `writable_roots` 可写、全盘可读。
- `available()`：`landlock_create_ruleset(NULL, 0, VERSION)` 探 ABI。
- 网络维度：ABI≥4 用 Landlock TCP 限制；否则组合 `unshare --net`（单独 CLONE_NEWNET
  不需要 bwrap 那套 mount namespace，容器成功率更高）。→ 该 backend 可能同时有
  `preexec`（文件）与 `wrap_command`（unshare-net）。
- `_BACKEND_ORDER = (BWRAP, LANDLOCK)` 做降级；更老内核仍 fail-closed。

**开放问题**：内核 <5.13 无 Landlock 的最终 fallback 策略（fail-closed 还是允许
显式降级到 host）。

### P3 — seccomp（重估，价值回升但非首要）

**动机**：混合审批下沙箱是主防线，seccomp 补内核攻击面与更彻底的 fork bomb 兜底。

**难度**：中，**有依赖陷阱**。bwrap `--seccomp` 要生成 BPF；libseccomp 的 Python
绑定是 C 依赖，**会破坏纯 Python / Cython 打包**；绕开就得手写 `sock_filter` BPF
并按 x86_64/aarch64 各维护一份 syscall 号（hacky）。macOS 不需要（Seatbelt 已管
syscall 层），是 Linux-only 补丁。

**裁决**：即便沙箱成主防线，只要威胁模型仍是"会犯错的 agent"而非"主动逃逸的敌意
代码"，内核攻击面就不是主要向量。**维持后置**，除非走向"沙箱内完全免审批"或需要
跑真正敌意代码。挂 backlog。

### 旁支 — 全盘可读的"读取即泄露"

**问题**：`--ro-bind / /` / Seatbelt allow-default-read 让 agent 能读 `~/.ssh`、
`~/.aws`、`.env`，再经命令输出喂给 LLM。禁网 + 禁写挡不住"读出来打印"。

**现状**：这是整个"轻量沙箱"流派（含 Claude Code）共同的天花板，文档已诚实标注。

**默认模式下是否收紧**：若要防，需 deny-by-default 文件系统（只暴露必需路径）或
gVisor/VM —— 摩擦大增，与"低摩擦默认模式"冲突。**倾向不收紧，维持文档标注**，
列为已知残留。

## 5. 优先级与阶段建议

| 项 | 优先级 | 难度 | 状态 |
|---|---|---|---|
| P0 混合审批 | 主线 | 中高 | 待定"出界"实现路径（A/B/C） |
| P1 网络 allowlist | 第一刚需 | 高 | 建议分阶段（先放行→后 proxy） |
| P2 Landlock 降级 | 第二刚需 | 中低 | 接缝现成、无依赖 |
| P3 seccomp | 后置 | 中（依赖坑） | backlog |
| 旁支 全盘可读 | 不做 | — | 维持文档标注 |

**建议路线**：P2（Landlock，成本最低、消除容器开箱报错）→ P1 轻量版（暴露
`allow_network`，缓解禁网痛点）→ P0（混合审批，价值兑现）→ P1 完整版（proxy
allowlist，把网络边界收回）→ P3 视情况。

> 说明：P2 先行是因为它独立、低成本、无依赖；但 P0 混合审批是整个方向的价值核心，
> 若希望尽早验证产品形态，也可 P0 与 P1 轻量版并行先行。排序待 review 定。

## 6. 需 review 拍板的开放决策

1. **P0 "出界"实现路径**：A（失败自适应）/ B（静态预判+escalation）/ C（失败后
   LLM 裁决重跑）。倾向 C。
2. **P1 网络目标形态与阶段**：是否接受"先默认放行、后 proxy allowlist 收回"的
   两段式；完整 proxy 的投入意愿。
3. **P2 更老内核 fallback**：无 Landlock（内核 <5.13）时 fail-closed 还是允许显式
   降级 host。
4. **默认模式切换的兼容**：`--tool-mode` 默认值改动、既有 host 用户与文档、跨主机
   resume（沙箱模式 resume 到无后端主机）的行为。
5. **实施排序**：P2 先行 vs P0/P1 并行先行。

## 7. 明确不做的 & 未来触发条件

- **seccomp**：后置 backlog。触发：走向沙箱内完全免审批，或需跑主动逃逸的敌意代码。
- **deny-by-default 文件系统 / gVisor / microVM**：不做。触发：威胁模型升级到"防
  定向数据外泄 / 内核逃逸"。
- 现有 `SandboxBackend` / `SandboxSpec` 接缝已保证上述任一触发成立时都能低成本接回，
  无需现在预先兑现。
