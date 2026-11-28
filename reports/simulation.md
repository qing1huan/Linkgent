# 模拟验收报告

2026-11-28 · Linkgent 事件游标测试仓库 · Linux x86_64

同一基线的两个交接方向都到达 `DONE`。两个最终候选均通过游标边界、事件升序和流末尾三个独立断言。本次演练的编辑、人工确认和审查由模拟驱动完成。

| 交接方向 | 门禁记录 | 最终集成 SHA | 总耗时 | 脚本在人工交接状态的时长 |
|---|---|---|---:|---:|
| Codex → 人工副本 | 首次失败，交回后通过 | `89e37f0e7ee1dac01dcf607ab68667f82298a707` | 4.424 s | 0.931 s |
| 人工副本 → Codex | 返回快照经新运行修改后通过 | `4b0ecff61a0ff4c2aa7808e1c85f7e3c6b98766c` | 3.047 s | 0.935 s |

共同基线为 `e49ca37b83e603acf06f8b438af88b8d985718dd`。独立验收使用 `linkgent:sqlite-query src/events.sql`，契约为 `32e63e28a47d1da83f7a1029073d08534c3d0163`，受信门禁摘要为 `b03e3431cbec311da8a6b1d89599a740c64b6132356b90f907029dd88358391d`。两个结果的退出码都是 0。三次门禁尝试中两次通过，两次最终交付均通过。

## 里程碑

| 阶段 | 已执行并核对的结果 | 覆盖边界与后续验证 |
|---|---|---|
| M0 现状 | 对应 GitHub 仓库为空，在独立分支建立项目。Git 2.56.1、Python 3.12.14、SQLite 3.53.1。另盘点了 Node 24.22.3 与 pnpm 11.25.0。`doctor` 分别覆盖缺少可执行文件、未登录的协议模拟和显式模拟模式。 | 实现采用 Python 标准库。原生认证探测另见真机报告。 |
| M1 本地闭环 | CLI、本机守护进程、SQLite WAL 和六项 MCP 工具进入实际测试。故意留下排序错误，门禁拒绝候选并进入修复。越界修改被拒绝，集成引用停在原头。 | 此主机执行了受限 SQLite 查询门禁。外部命令门禁须在通过 OS 隔离预检的主机上执行。 |
| M2 故障与交接 | 核对修改过的 HEAD、暂存后再编辑、未跟踪文件、删除、重命名、二进制、可执行位和相对链接。无总结退出仍可导出失败断言和新增文件。覆盖重复导入、重复提交、旧租约、采集期间变化、契约更新及基线移动。 | 已在 Linux 的中文及空格路径运行。Windows junction、文件锁及 macOS 原生进程行为待实机复测。 |
| M2 合并与恢复 | 分别在持久化意图前、意图后、更新 Git 引用后三处终止临时内核进程，再重新打开数据库。断言只记一次合并，出现第三个头时保留该头。 | 另验证了集成分支被检出时暂停，释放后按原意图继续。 |
| M3 协议模拟 | stdio 协议测试覆盖账户类别、启动线程和回合、工具发现、权限拒绝、限流、超时与中断。 | 真实模型编辑和模型端工具回调需要原生订阅联调。 |
| M4 流程演练 | 正向注入一次限流。反向从人工副本开始，带提交和未跟踪文件交回，再由新运行完成。两个方向使用相同的锁定验收。 | 真实客户端的两个方向见单独报告。 |

## 证据

正向交接编号为 `e9ed1fd858724b40b8f3ddc2c1a0bc6a`，返回快照为 `24bcd15cc5cbe28fffd2ed270d36d5805e4d9961`。排序失败绑定候选 `4d70178b9b9783b4329e28a89c479728b2a0420a`，失败工件为 `e174230ad8b303bf4d815a116ed066b77490e16b7e092980c73d7ec529fd96a6`。最终通过的工件为 `114479c8699a91f52fcd5dc71316d9b75b1c2ae3b7c0a5e8050870304c0f1600`。

反向交接编号为 `2ac146c81c624471af3dddf7e2e1ca29`，返回快照为 `14763a2f24f2d74d83291ba8267c904a2db86ada`。最终通过的工件为 `c910e8a9ba8ca8f4b64fe17d9381726f7345775054d61a02cb2d287e594dda61`。

已直接核对两份仓库的 `refs/heads/linkgent/integration`、原工作分支 HEAD、每份门禁工件的 SHA-256，以及每项任务唯一的成功合并意图。数据库完整性及外键检查通过。已结束的任务均无活动租约。

## 复跑

```sh
python3 -m unittest discover -v
python3 -m linkgent doctor --simulated --json
python3 -m linkgent doctor --codex linkgent-absent-codex --json
python3 examples/rehearse.py --out ../linkgent-simulation
```

v0.1 自动化套件共 32 项。本次运行的 `simulation.json` 位于演练输出目录，包含每个方向的 runId、检查点、门禁历史、集成引用和计时。`data/artifacts/` 按摘要保存原始结构化证据。汇总时间是一次本机模拟观测。

## v0.2 本地工作台

Linux 上的 39 项自动化测试全部通过。新增用例包含官方协议模拟端的登录及取消、原生线程续聊、停止生成、重开历史、本机浏览器会话、普通 Git 仓库和人工副本交回。两个方向均重新运行至 `DONE`，集成引用与获验候选一致。

| 测试仓库的交接方向 | 本次候选提交 |
| --- | --- |
| Codex 模拟端 → 人工副本模拟端 | `c37e58081d3d470ee9e8dc21400ba9032a0ef31f` |
| 人工副本模拟端 → Codex 模拟端 | `babf581874415f0e0cd078d373bacf910e300474` |

Chromium 真实浏览器测试连接本机服务，使用模拟账号返回值，依次完成登录、两轮对话、刷新后恢复、选择测试仓库、交回改动、查看差异和批准候选。390 像素视口下的菜单和页面宽度也通过检查。从 GitHub main 全新克隆到带空格的目录后，启动器、39 项测试及这个浏览器流程均再次通过。Windows、macOS 和 Ubuntu 运行器各自通过了 7 项工作台协议与 Git 用例。[三平台运行记录](https://github.com/qing1huan/Linkgent/actions/runs/46113258305)

```sh
python tests/smoke_launcher.py
python -m unittest discover -v
python examples/rehearse.py --out ../linkgent-studio-simulation
# 可选，测试环境需有 Python Playwright 和 Chromium
python tests/browser_studio.py --chromium /usr/bin/chromium
```

## v0.3 模型选择与中央对话区

完整自动化套件 46 项全部通过。使用本机协议模拟端覆盖分页模型列表、隐藏及重复模型、旧会话、列表读取失败、同一线程切换模型，以及生成途中补充和停止。测试分别核对了线程和回合的模型参数、原生补充回执以及磁盘中的会话历史。测试仓库两个方向均到达 `DONE`，Codex 起步的候选为 `5caefbc54b1e`，Antigravity 起步的候选为 `e1aa3220e404`。

Chromium 浏览器用例在桌面和 390 像素手机视口执行，覆盖中央对话、Enter 发送、Shift + Enter 换行、中文输入法确认、刷新恢复、手机深色外观，以及测试仓库的快照交回和批准。可用上面的 `tests/browser_studio.py` 命令复现。

[真机联调报告](live.md) · [本机运行说明](../README.md)
