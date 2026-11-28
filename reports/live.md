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

## v0.2 启动与官方协议实测

在 Linux x86-64 上，启动器实际下载了固定版本的 uv 和私有 Python 3.12，并在仅提供系统基础工具的 PATH 下成功启动工作台。使用现有 Python 再次打开启动器也通过，工作台复用了同一个本机服务。

应用的安装器实际下载并校验 OpenAI 发布的完整 Codex 0.172.0 包。用这份原生程序执行 `initialize` 和 `account/read`，认证类型为 `chatgpt`，个人套餐为 `unknown`。原生 `account/login/start` 返回通过官方域名检查的 HTTPS 授权页，随后 `account/login/cancel` 返回 `canceled`。工作台的真实对话配置成功执行 `thread/start`，此次检查在提交模型请求前结束。

在 GitHub 的 Windows、macOS 和 Ubuntu 干净运行器上，也分别通过了启动、重开、安装官方 Codex、原生账户读取、取得官方 HTTPS 授权页和取消授权。Windows 另从没有 Python 的 PATH、含中文及空格的目录下载安装私有 Python，并成功重开工作台。运行器在授权页发出后取消流程，未使用个人订阅。[三平台运行记录](https://github.com/qing1huan/Linkgent/actions/runs/46113258305)

本次 Linux 开发设备缺少官方 Antigravity 桌面客户端，个人付费身份和仓库执行沙箱也仍待验证。工作台未在此设备完成个人账号授权回调或真实模型回复。真实订阅双向交接仍为 **0/2**。

## v0.3 模型选择与对话

在 Linux 实机上从工作台启动官方 Codex 0.172.0，浏览器的模型菜单显示了该客户端为已连接 ChatGPT 账号返回的 11 个可见模型。通过页面在同一条原生线程上依次选用 `gpt-6.2-sol` 和 `gpt-6.2-astra`，两次线程回执的模型均与选择一致。另一次运行中，原生 `turn/steer` 确认了针对当前回合的补充消息。

两次生成请求均收到官方服务的 `AUTH_REQUIRED`，实际文本回复为 0 条。此环境需要重新授权才能验证订阅下的完整对话。这次测试使用开发机账号，用户 Windows 上的账号和真实订阅双向交接仍待联调。

## 完成真机验收

在能识别个人订阅并通过沙箱预检的同一台设备上运行两个官方客户端。用 `examples/live.py prepare` 创建两份相同基线的仓库。在官方 Antigravity 打开输出的 `directory`，亲自发起修改并保存。确认返回时记录客户端版本和所用个人订阅。Codex 起步的方向需先观察到模型读取契约并产生稳定改动。

每个方向均须有匹配的交接编号、返回摘要、模型端工具回调、候选门禁和本地集成 SHA。收尾时对确切 SHA 作人工审查，并用 `examples/live.py report` 重新计算结论。逐条操作见运行说明。

[本机运行说明](../README.md) · [模拟验收报告](simulation.md)
