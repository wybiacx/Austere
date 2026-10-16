# Host 水位测试在 Windows 管道写满后阻塞

> **结案（2026-10-16）**：已修复并通过 Windows 验证。修复 commit：与本结案说明同一提交（父提交 `67833c06`）。
> 测试增加并发消费者、有界等待和清理，保留原消息规模、水位与模式断言；生产 transport 不变。
> 完整 transport 文件和 Windows 全量测试通过，最终全量为 `6248 passed, 241 skipped`。
> POSIX 实机按本轮验收范围留待后续，不影响已复现的 Windows 阻塞问题结案。原诊断保留如下。

- 状态：已确认，未修复。测试依赖了平台管道容量。
- 发现日／记录日期：2026-10-16。
- 诊断基线：`fa941b7f202aba939a8843eb8270aa0730d2de32`；Windows 11 AMD64（10.0.26200），Python 3.12.11，pytest 9.0.3。
- 来源：`issues/windows-host-transport-test-deadlock.md`。旧目录已弃用且被 Git 忽略，原文件保留。
- 汇总：[Windows 验证报告](2026-10-16-windows_verification.md)。

## 已测量的事实

`tests/host/test_transport.py::test_modes_leave_only_below_half_the_soft_limit` 在 15 秒后仍未结束。外层超时终止了测试进程，报告 `subprocess.TimeoutExpired`。

5 秒时线程栈停留在：

```text
工作线程：austere/host/transport.py:389 _write_all -> os.write
         tests/host/test_transport.py:239 record
主线程：Windows asyncio 事件循环
```

同文件其余测试的结果为 `16 passed, 1 deselected in 0.26s`。其中 deselected 用例已按上述方式单独运行。

## 代码证据与根因

[测试第 229–253 行](../../../tests/host/test_transport.py#L229) 将 `_BATCH_BYTES` 设为 1，创建 `os.pipe()`，排入四条各含 1050 个 `x` 的 `host.note`，随后等待 `transport.flush()`，但没有启动管道读取方。

[transport.py:357–395](../../../austere/host/transport.py#L357) 在线程中阻塞写入 batch；写入完成后才扣减 pending bytes，最终设置 `_idle`。管道写满后无人消费，flush 便一直等待。

本机 `GetNamedPipeInfo` 测得容量为 4096 字节，四条编码消息合计 4476 字节。测试假设所有消息都能先写入管道，再等待 flush，这在本机不成立。修复应给测试添加消费者，保留生产 Host 对未读数据的处理语义。

## 有界复现

```powershell
uv run --no-sync python -c "import subprocess,sys; subprocess.run([sys.executable,'-m','pytest','tests/host/test_transport.py::test_modes_leave_only_below_half_the_soft_limit','--assert=plain','-q','--tb=short','-o','faulthandler_timeout=5'],timeout=15)"
uv run --no-sync pytest tests/host/test_transport.py -k "not test_modes_leave_only_below_half_the_soft_limit" --assert=plain -q --tb=short
```

`faulthandler_timeout` 只转储线程栈，不会终止测试，因此需要外层硬超时。

## 对照实验

在独立诊断进程中保留四条消息、原水位和单条 batch，增加读取线程，并对 `flush()` 设置 5 秒上限。结果：

```text
capacity = 4096
payload = received = 4476
pending_bytes = [4476, 3357, 2238, 1119]
modes = ['trimming', 'trimming', 'trimming', 'normal']
reader_finished = True
```

原模式列表及 `2000 < seen[2][0] < 4000` 条件均成立。诊断结束后回收了 writer、读取线程和描述符，原测试未改动。

## 修复方向与验收建议

为测试提供并发消费者，失败或超时时也要能释放写入方。保留消息数量、水位关系和全部模式断言；缩小消息、延长等待或跳过 Windows 都无法验证原场景。修复后在 Windows 和 POSIX 运行单例、整文件及全量测试。

## 未决问题

补丁尚未实施，完整单进程全量测试也未运行。本次仅覆盖该文件的 17 个用例，Host 其余背压与断连场景仍待验证。

## 2026-10-16 修复进展

原阻塞在外层 10 秒硬超时下再次复现。测试加入并发非阻塞消费者、5 秒等待上限和任务／描述符清理；保留原消息、水位、batch 与模式断言，并检查接收字节及消息完整性。未修改生产 transport。

修复后在外层 90 秒硬超时保护下运行完整 transport 文件与三个短 ID 关联文件，默认断言模式得到 `150 passed, 1 skipped in 4.57s`。POSIX 实机未验证；最终 Windows 回归结果见[汇总报告](2026-10-16-windows_verification.md#2026-10-16-修复与验收进展)。
