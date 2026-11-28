# 真实订阅联调报告

2026-11-28 · Linux 6.18.57 x86_64 · Codex CLI 0.172.0-alpha.2

真实双向验收进度为 **0/2**。官方 App Server 已通过原生握手。当前账号的个人付费套餐仍待核实，当前机器的 Codex 执行沙箱也未通过预检。

| 里程碑 | 本次实测 | 状态 |
|---|---|---|
| M0 原生探测 | 从已安装 CLI 导出协议，核对初始化、账户、线程、MCP 发现、回合和中断的六份请求 schema。通过 stdio 执行 `initialize → initialized → account/read`。 | 原生握手通过，认证类型 `chatgpt`，套餐 `unknown`。 |
| M3 真实 Codex | 对已锁定的测试任务实际执行 `codex-local` 启动。Linkgent 读取原生账户信息，个人订阅检查未通过。 | `WAITING_USER / AUTH_REQUIRED`。真实回合、模型编辑、模型侧 `nexus_read_context` 和已验候选均待测。 |
| M4 Codex → Antigravity | 已建首个真实方向的任务和独立基线。 | 等待个人订阅及沙箱预检通过后产生原生修改，再导出给用户。 |
| M4 Antigravity → Codex | 已从相同基线导出独立人工副本和交接单。当前主机的探测未发现官方 Antigravity 客户端。 | `WAITING_USER / INTERACTIVE_HANDOFF`。等待用户通过官方客户端修改、确认返回及真实 Codex 接续。 |

两个真实方向的初始及当前集成 SHA 均为 `e49ca37b83e603acf06f8b438af88b8d985718dd`。Codex 起步任务为 `3f9ea68f2da54ae1a25f1446b0ed8fd1`。Antigravity 起步任务为 `5ac1483714274862b7d141865eaae16a`，交接编号为 `92bdb50c6407479cb1b22e74e985e056`。

真实回合数、已验候选数和实际观测到的供应商限流数均为 0。真实验收通过率、用户补充上下文次数、人工等待总时长和首次有效改动耗时尚无样本。

## 已执行的命令

```sh
codex app-server generate-json-schema --experimental --out /tmp/linkgent-protocol-full
python3 -m linkgent doctor --json
python3 examples/live.py prepare --out /workspace/Linkgent-evidence/live
python3 examples/live.py start --direction codex-first --out /workspace/Linkgent-evidence/live
python3 examples/live.py report --out /workspace/Linkgent-evidence/live
```

Codex 的原生状态目录在默认云沙箱中为只读。本次原生探测使用了限定到该目录的写权限，认证仍由官方 CLI 管理。`doctor` 实测 Codex 沙箱预检失败，通用命令门禁的 bubblewrap 预检也失败。Windows、macOS 的原生登录、进程树、文件锁、换行和双向交接仍待测。

## 完成真机验收

在能识别个人订阅并通过沙箱预检的同一台设备上运行两个官方客户端。用 `examples/live.py prepare` 创建两份相同基线的仓库。在官方 Antigravity 打开输出的 `directory`，亲自发起修改并保存。确认返回时记录客户端版本和所用个人订阅。Codex 起步的方向需先观察到模型读取契约并产生稳定改动。

每个方向均须有匹配的交接编号、返回摘要、模型端工具回调、候选门禁和本地集成 SHA。收尾时对确切 SHA 作人工审查，并用 `examples/live.py report` 重新计算结论。逐条操作见运行说明。

[本机运行说明](../README.md) · [模拟验收报告](simulation.md)
