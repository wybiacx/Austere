# SDK 使用示例

本文集中提供公共 Python SDK 的调用示例。接口、状态和生命周期契约见
[SDK API 参考](agent_reference.md#sdk-api)，安装与 CLI 用法见[当前用户指南](user_guide.md)。
配置使用 `ClientConfig`；版本指南中的旧扁平关键字不适用于当前接口。

在运行 Python 应用的环境中安装 Austere。CLI 的独立工具环境不会把 SDK 安装到其他 Python 环境。
CLI 首次向导或 `austere init` 保存的配置可直接用于 `austere.ask("你好")`，无需指定服务商。
下文显式传入 `provider="deepseek"` 的例子要求配置 DeepSeek，想沿用默认服务时去掉此参数。
独立应用的隔离选项见[连接与鉴权](setting_json/README.md#连接与鉴权)。
下面每个 Python 代码块都可以独立保存为脚本运行；如果已经处于异步环境中，直接
`await main()`，不要再次调用 `asyncio.run()`。示例中的工作区 `.` 指当前目录。

## 一次性调用

```python
import asyncio

import austere


async def main():
    config = austere.ClientConfig(workspace=".", provider="deepseek")
    result = await austere.ask("分析项目", config=config, timeout=120)
    print(result.answer)
    print(result.status, result.finish_reason)


if __name__ == "__main__":
    asyncio.run(main())
```

`austere.ask()` 负责启动和关闭资源。需要连续对话时使用下面的 `Client`。

## 多轮对话与流式输出

```python
import asyncio

import austere


async def main():
    config = austere.ClientConfig(workspace=".", provider="deepseek")
    async with austere.Client(config) as client:
        first = await client.ask("分析项目结构", timeout=120)
        texts = {}
        async with client.stream("检查测试覆盖", timeout=120) as turn:
            async for event in turn:
                if event.type == "text_delta":
                    texts[event.message_id] = texts.get(event.message_id, "") + event.text
                elif event.type == "text_reset":
                    texts[event.message_id] = ""
                elif event.type == "message_completed":
                    texts[event.message_id] = event.message.content
            second = await turn.result()

        assert first.run_id == second.run_id
        print(second.answer)
        print("本轮消息数：", len(second.messages))
        print("会话消息数：", len(client.history().messages))


if __name__ == "__main__":
    asyncio.run(main())
```

`texts` 可以绑定到宿主应用的界面。中途重试会发送 `text_reset`，应清除对应消息的临时文本；
`message_completed` 是完整替换值，不应再追加一次。流上下文提前退出时会停止并等待当前回合收尾。

## 回合中补充指示

```python
import asyncio

import austere


async def main():
    config = austere.ClientConfig(workspace=".", provider="deepseek")
    async with austere.Client(config) as client:
        async with client.stream("检查测试覆盖", timeout=300) as turn:
            async for event in turn:
                if event.type == "turn_started":
                    # 宿主收到用户在回合运行中的新输入时调用 steer。
                    receipt = client.steer("重点看错误处理分支")
                    if receipt.status != "accepted":
                        print("回合已结束，改作新消息发送")
                elif event.type == "user_steered":
                    print("已送达：", event.text)
            result = await turn.result()

        for text in result.returned_steers:
            await client.ask(text, timeout=300)


if __name__ == "__main__":
    asyncio.run(main())
```

`steer()` 不开新回合，也不排队：`closed` / `no_turn` 和 `returned_steers` 中的文本都由宿主作为新消息发送。
规则见[回合中补充指示](agent_reference.md#sdk-steer)。

## 附带宿主上下文

```python
import asyncio

import austere


async def main():
    config = austere.ClientConfig(workspace=".", provider="deepseek")
    context = [
        austere.HostContext("当前项目", "动量因子研究", ref="project:42"),
        austere.HostContext("选中代码", "def signal(bar):\n    return bar.close > bar.open"),
    ]
    async with austere.Client(config) as client:
        result = await client.ask("这个信号有什么问题？", context=context, timeout=120)
        print(result.answer)
        for message in client.history().messages:
            if message.role == "user":
                print(message.content, [(item.label, item.ref) for item in message.context])


if __name__ == "__main__":
    asyncio.run(main())
```

上下文与正文一起以用户身份发给模型；`history()` 中 `content` 只含正文，上下文在 `context` 中，
`ref` 原样保留，供界面重放时关联业务对象。格式见[宿主上下文](agent_reference.md#host-context)。

## 接入审批与问答

```python
import asyncio

import austere


async def approve(request: austere.ApprovalRequest) -> austere.ApprovalDecision:
    # 将这里替换为实际 UI 的审批等待逻辑；预览位于 request.preview。
    return austere.ApprovalDecision("deny", feedback="本示例仅允许分析")


async def answer(request: austere.QuestionRequest) -> austere.QuestionResponse:
    # 将这里替换为实际 UI 的答案收集逻辑；题目位于 request.questions。
    return austere.QuestionResponse(canceled=True)


async def main():
    config = austere.ClientConfig(workspace=".", provider="deepseek")
    async with austere.Client(config, on_approval=approve, on_question=answer) as client:
        result = await client.ask("检查项目", timeout=120)
        print(result.answer, result.finish_reason)


if __name__ == "__main__":
    asyncio.run(main())
```

这是安全默认的接入骨架，不会自动批准工具或代替用户回答。实际审批回调返回
`ApprovalDecision("approve" | "deny" | "cancel")`；问答回调返回
`QuestionResponse(answers={题目 ID: QuestionAnswer(selected=(选项 ID,), custom="...")})`。
回调应异步等待用户响应，不阻塞事件循环。

一次性 `austere.ask()` 同样接受 `on_approval` 和 `on_question`。

## 注册宿主工具

```python
import asyncio

import austere


async def lookup_order(call: austere.HostToolCall) -> austere.HostToolResult:
    # 将这里替换为业务查询；call.tool_call_id 与 ToolStarted 事件的 id 相同，便于关联。
    order_id = call.arguments["order_id"]
    return austere.HostToolResult(text=f"order {order_id}: shipped", data={"order_id": order_id, "status": "shipped"})


ORDER_TOOL = austere.HostTool(
    name="lookup_order",
    description="Look up an order by id.",
    schema={"type": "object", "properties": {"order_id": {"type": "string"}}, "required": ["order_id"]},
    risk=austere.RiskLevel.NETWORK,
    handler=lookup_order,
)


async def main():
    config = austere.ClientConfig(workspace=".", provider="deepseek", approval="auto")
    async with austere.Client(config, tools=[ORDER_TOOL]) as client:
        result = await client.ask("订单 A-1 发货了吗？", timeout=120)
        print(result.answer)


if __name__ == "__main__":
    asyncio.run(main())
```

宿主工具与内建工具走同一条执行流程：声明的 `risk` 决定策略与审批（上例用 `approval="auto"` 免审批；
`manual` 下 `network` 风险会先经 `on_approval`），`tool_selection` 同样过滤。handler 返回
`HostToolResult` 或字符串，抛异常记为失败调用；取消、超时与结果语义见[宿主工具契约](agent_reference.md#sdk-host-tools)。
一次性 `austere.ask()` 同样接受 `tools`。

## 计划审阅

```python
import asyncio

import austere


async def review(request: austere.ApprovalRequest) -> austere.ApprovalDecision:
    if request.tool_name != "exit_plan_mode":
        return austere.ApprovalDecision("deny")
    plan = request.preview.content if request.preview else ""
    print(plan)
    # 将这里替换为实际 UI：批准，或附带修改意见打回。
    if "测试" not in plan:
        return austere.ApprovalDecision("deny", feedback="补充测试步骤")
    return austere.ApprovalDecision("approve")


async def main():
    config = austere.ClientConfig(workspace=".", provider="deepseek", auto_plan=True)
    async with austere.Client(config, on_approval=review) as client:
        result = await client.ask("为登录模块加上重试", plan=True, timeout=600)
        print(result.answer, result.finish_reason)


if __name__ == "__main__":
    asyncio.run(main())
```

`plan=True` 由宿主发起计划回合，`auto_plan=True` 允许 Agent 自行进入计划模式。带 feedback 的
`deny` 会让 Agent 在同一回合修改计划并再次提交；不带 feedback 的 `deny` 或 `cancel` 结束回合。
即使 `approval="auto"`，计划默认仍交给回调审阅。

用户想放弃计划、直接对话时，宿主在空闲时退出计划模式；回合进行中要先停止：

```python
if client.status().plan_mode:
    if client.status().state != "idle":
        client.request_stop()  # 等当前回合结束后再退出
    else:
        await client.exit_plan_mode()  # 不等于批准计划
```

规则见[计划审阅](agent_reference.md#sdk-plan-review)。

## 外部通知与空闲唤醒

```python
import asyncio

import austere


async def wake_loop(client: austere.Client):
    while True:
        await client.wait_for_wake()
        if client.status().state != "idle":
            continue  # 宿主刚发起了新消息回合；待处理通知会在其中送达
        async with client.wake_stream(timeout=300) as turn:
            async for event in turn:
                if event.type == "turn_started":
                    print("唤醒回合：", event.trigger)
            result = await turn.result()
        print(result.answer)


async def main():
    config = austere.ClientConfig(workspace=".", provider="deepseek")
    async with austere.Client(config) as client:
        waker = asyncio.create_task(wake_loop(client))
        await client.ask("提交回测并等待结果", timeout=300)
        # 宿主的业务服务在作业结束时投递通知：
        client.notify("backtest-service", "回测 #17 完成：Sharpe 1.4，详情请查询作业 17")
        await asyncio.sleep(60)
        waker.cancel()


if __name__ == "__main__":
    asyncio.run(main())
```

开启 `ClientConfig(reminders=True)` 后，Agent 可以用提醒工具安排后续跟进，到期时同样经
`wait_for_wake()` 唤醒；提醒只在进程内有效，一次性 `austere.ask()` 中不能开启。

`notify()` 只在进程内排队，不会自行开回合；空闲时 `wait_for_wake()` 返回，由宿主决定何时调用
`wake_stream()` / `wake()`。宿主应串行调度唤醒回合与用户消息：两者同时发起时，后到的一方会收到
`AustereStateError`。规则见[外部通知与唤醒](agent_reference.md#sdk-wake)。

## 后台任务

```python
import asyncio

import austere


async def main():
    config = austere.ClientConfig(workspace=".", provider="deepseek", background_explore=True)
    async with austere.Client(config) as client:
        async with client.stream("梳理支付模块的调用链，可以后台探索") as turn:
            async for event in turn:
                if event.type == "background_task_started":
                    print("开始：", event.kind, event.task_id, event.description)
                elif event.type == "background_task_finished":
                    print("结束：", event.kind, event.task_id, event.reason)

        for task in client.background_tasks():  # 只含运行中的任务
            print(task.kind, task.task_id, task.description, round(task.elapsed_seconds))
            # 用户在界面上点了终止：
            result = await client.kill_background_task(task.kind, task.task_id)
            print(result.status)  # killed / terminating / already_finished / not_found

        # 完成或终止的通知经唤醒送达 Agent，见上一节的 wake_loop。
        await client.wait_for_wake()
        print((await client.wake()).answer)


if __name__ == "__main__":
    asyncio.run(main())
```

`background_explore` 默认关闭，一次性 `austere.ask()` 中不能开启。列表和终止在回合进行中也可调用；
开始/结束事件只出现在活动回合的流里，界面状态以列表为准。`close()` 会结束本 Client 启动的 bash
后台进程。规则见[后台任务](agent_reference.md#sdk-background-tasks)。

## 切换模型与推理强度

```python
import asyncio

import austere


async def main():
    config = austere.ClientConfig(workspace=".", settings_file="./austere-models.json")
    async with austere.Client(config) as client:
        status = client.status()
        print("当前：", status.provider, status.model, status.reasoning)
        for model in client.models():
            options = client.reasoning_options(model.provider, model.model)
            print(model.provider, model.model, model.current, options.options)

        result = await client.set_model("ds", "pro", reasoning="max")  # 只在空闲时调用
        if result.status == "rejected":
            print("未切换：", result.code)  # 例如 context_budget、images
        print((await client.ask("继续")).answer)


if __name__ == "__main__":
    asyncio.run(main())
```

候选来自 `settings_file` 中的 provider 和 model 目录；`read_settings=False` 时只有内置候选。`llm_options`
只作用于启动时的模型，切回它时重新生效。回合进行中调用 `set_model` 抛 `AustereStateError`。
规则见[模型切换](agent_reference.md#sdk-model-switching)。

## 保存与恢复

```python
import asyncio

import austere


async def main():
    config = austere.ClientConfig(workspace=".", provider="deepseek")
    async with austere.Client(config) as client:
        result = await client.ask("检查项目", timeout=120)
        saved = await client.save_run()
        print(result.finish_reason, saved.run_id)

    async with austere.Client(config) as client:
        info = await client.load_run(saved.run_id)
        recovery = client.rollback_recovery()
        if recovery is not None and recovery.pending:
            print("回滚尚未完成，请先检查并选择恢复方式。", recovery)
            return
        if info.can_resume:
            result = await client.resume(timeout=120)
        else:
            result = await client.ask("继续检查其他模块", timeout=120)
        print(result.answer)


if __name__ == "__main__":
    asyncio.run(main())
```

`load_run()` 只加载，不自动执行。只有存在可恢复节点时才调用 `resume()`；
正常回答后等待新输入的会话，通过 `ask()` 继续。默认使用持久化存储，
需要跨 Client 或进程加载时不要改为 `run_store="memory"`。

## 处理未完成回滚

这个脚本加载明确的 run ID，默认只检查。用户确认处理方式后，通过 `--action retry` 或
`--action abandon` 再执行。它不发起新的回滚，也不自动选择处理方式。
阶段、已恢复文件与 force 的含义见[回滚恢复契约](agent_reference.md#rollback-recovery)，
返回值与异常见 [SDK 恢复接口](agent_reference.md#sdk-rollback-recovery)。

```python
import argparse
import asyncio

import austere


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("run_id")
    parser.add_argument("--action", choices=("inspect", "retry", "abandon"), default="inspect")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    if args.force and args.action != "retry":
        parser.error("--force 只能与 --action retry 一起使用")

    config = austere.ClientConfig(workspace=".", provider="deepseek")
    async with austere.Client(config) as client:
        info = await client.load_run(args.run_id)
        for warning in info.warnings:
            print(warning.code, warning.message)
        recovery = client.rollback_recovery()
        if recovery is None:
            print("此 run 没有回滚恢复记录。")
            return
        print(recovery)
        try:
            if args.action == "retry":
                recovery = await client.retry_rollback(force=args.force)
            elif args.action == "abandon":
                recovery = await client.abandon_rollback()
            else:
                return
        except austere.AusterePersistenceError as exc:
            print(exc)
            print(client.rollback_recovery())
            return
        print(recovery)


if __name__ == "__main__":
    asyncio.run(main())
```

例如保存为 `recover_run.py` 后，先运行 `python recover_run.py <RUN_ID>` 查看状态。
需要继续时运行 `python recover_run.py <RUN_ID> --action retry`；放弃时明确改用
`--action abandon`。新进程恢复需要持久化 run store。

## 无人值守时筛选工具

```python
import asyncio

import austere


async def main():
    config = austere.ClientConfig(
        workspace=".",
        provider="deepseek",
        tool_selection=austere.ToolSelection(
            allow_risks=frozenset({austere.RiskLevel.SAFE, austere.RiskLevel.READS_FS}),
            deny_names=frozenset({"ask_user_question"}),
        ),
    )
    result = await austere.ask("只读分析项目", config=config, timeout=120)
    print(result.answer, result.finish_reason)


if __name__ == "__main__":
    asyncio.run(main())
```

工具筛选限制模型能看到的工具，不会放宽执行时的策略检查。默认遇到需要审批的调用仍会拒绝并停止；
如需拒绝后继续，可显式设置 `ClientConfig.on_denied="continue"`，并提供有限的步数或执行时限。
停止或超时不等于回滚已经发生的副作用。

## 隔离运行目录

```python
import asyncio

import austere


async def main():
    config = austere.ClientConfig(
        workspace=".",
        provider="deepseek",
        read_settings=False,
        home="~/.my-app/austere",
        skills_dirs=["./app_skills", "~/.my-app/austere/skills"],
    )
    async with austere.Client(config) as client:
        result = await client.ask("分析项目", timeout=120)
        print(result.answer)


if __name__ == "__main__":
    asyncio.run(main())
```

runs 存储和 memory 默认放在 `home` 下，也可以用 `run_store_path`、`memory_root` 单独指定。
`skills_dirs` 替换全局 skills 层，后列的目录覆盖前列的同名 skill。设置文件不跟随 `home`；
本例关闭了设置读取，凭据需来自环境变量。规则见[资源路径](agent_reference.md#sdk-resource-paths)。
