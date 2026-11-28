# Linkgent

Linkgent 在本机 Git 仓库里交接一项代码任务。Codex 通过官方 App Server 工作。用户在官方 Antigravity 打开独立副本、发起工作并确认交回。守护进程保存检查点，在冻结的候选提交上运行验收，取得用户对该 SHA 的批准后更新本地 `refs/heads/linkgent/integration`。

运行需要 Python 3.11 或更高版本和 Git。项目使用 Python 标准库、SQLite WAL 和 Git CLI。从源码目录可以直接运行以下命令。文中的 `python` 指所选的 Python 3 解释器。

## 复跑离线测试

```sh
python -m unittest discover -v
python examples/rehearse.py --out ../linkgent-simulation
```

为每次演练选择一个新输出目录。脚本创建两个初始 SHA 相同的测试仓库，通过 CLI、本机 IPC 和 MCP stdio 完成两个方向的交接，并将候选、门禁及集成引用写入 `simulation.json`。

测试任务只涉及 Linkgent 事件游标。单条查询应按升序返回游标之后的事件。正向演练先修正边界，留下排序失败的证据和一个未跟踪文件，随后注入限流并交接。反向演练从独立人工副本开始，交回部分修改，再用新的运行完成验收。演练中的编辑、导入确认和审查均由脚本执行。

## 在同一台设备验证真实订阅

在已安装两个官方客户端的个人设备上运行。先通过 Codex 原生登录，再从 Linkgent 源码目录准备两份测试仓库。

```sh
python -m linkgent doctor --json
python examples/live.py prepare --out ../linkgent-live
```

`doctor` 检查原生握手、认证类别、个人套餐和沙箱预检。此次探测使用账户接口。套餐未知或预检失败时，CLI 提供等待原因。启动真实 Codex 的命令会使用当前个人订阅额度。两个方向共用事件游标验收与基线，各自拥有独立的任务、证据和集成分支。

### Antigravity → Codex

1. `prepare` 输出 `directory` 和 `instructions`。在官方 Antigravity 打开该目录，亲自发起一次部分修改，例如修正游标边界，留给 Codex 完成排序。保存并停止该副本的写入。
2. 运行 `preview`，核对变动及摘要。确认时填写摘要、实际客户端版本，并确认此次使用个人订阅。程序将这项声明与返回快照一起记录。
3. 运行 `resume` 让 Codex 从该快照继续。它必须通过本次运行的 MCP 读取契约。待门禁通过，检查 `report` 中的候选与验证结果，再批准确切的候选 SHA。

```sh
python examples/live.py preview --direction antigravity-first --out ../linkgent-live
python examples/live.py return --direction antigravity-first --out ../linkgent-live --confirm DIGEST --antigravity-version VERSION --confirm-personal-subscription
python examples/live.py resume --direction antigravity-first --out ../linkgent-live
python examples/live.py report --out ../linkgent-live
python examples/live.py approve --direction antigravity-first --out ../linkgent-live --candidate SHA
```

### Codex → Antigravity

```sh
python examples/live.py start --direction codex-first --out ../linkgent-live
python examples/live.py export --direction codex-first --out ../linkgent-live
```

等待 Codex 读取上下文并产生稳定的部分修改后执行导出。在官方 Antigravity 打开输出的副本，按交接页完成其余修改并停止写入。对 `codex-first` 方向依次执行 `preview`、`return`、`report`、`approve`，参数与上面的例子一致。此方向的 `return` 直接触发独立验收。

两个方向结束后再次执行 `report`。生成的 `live.json` 记录实际套餐探测、模型端工具调用、用户确认、等待时长、候选、门禁和引用。真实放行会核对交接顺序和快照归属。确认 Google 客户端及订阅的证据来源是用户。人工操作期间的首个可观测改动以交回为准。

## 接入自己的仓库

在选定的提交中放入需求、契约及固定验收入口。仓库内的 `fixtures/handoff-smoke/.nexus` 给出最小示例。为避免把未提交工作带入任务，`init` 使用 `--base` 指定的提交。默认数据目录与仓库分开，也可在命令前添加 `--data PATH` 选择本次实验的私有数据目录。

```sh
python -m linkgent init --repo /path/to/repo --base HEAD
python -m linkgent task create --repo /path/to/repo --spec .nexus/SPEC.md --contract .nexus/CONTRACTS/events.md --owned "src/**" --gate events
python -m linkgent task lock TASK
python -m linkgent task start TASK --profile codex-local --authorize
python -m linkgent task status TASK --json
python -m linkgent task events TASK --after 0 --json
python -m linkgent handoff export TASK --to antigravity-interactive
python -m linkgent handoff preview TASK --handoff HANDOFF
python -m linkgent handoff import TASK --handoff HANDOFF --action resume --confirm DIGEST
python -m linkgent task resume TASK --profile codex-local --authorize
python -m linkgent review decide TASK --candidate SHA --decision approve
```

任务可以直接从 `antigravity-interactive` 启动。导入的 `verify` 发送冻结内容去验收，`resume` 保留该检查点并等待下一次运行。交互终端可在一次导入中预览并确认。脚本应传入预览给出的摘要。控制命令支持 `--request-id ID` 幂等重放。收件箱以 `inbox list` 查看，通过 `inbox decide` 对确切的事项版本作决定。

## 存储、门禁和恢复

- 当前用户的守护进程串行裁决任务。一仓库可有一项活动任务。CLI 和运行专属 MCP 使用不同的本机端点，状态迁移和事件同事务提交。
- 私有 Git 对象库固定 HEAD 树、暂存树和工作树。捕获会读取两次，核对 HEAD、索引指纹和文件内容。在全新的 Git 副本里可恢复暂存后再编辑、删除、重命名、二进制、可执行位及允许的链接。副本只含必要内容，交接页与清单在其旁边。
- 每个文件上限为 8 MiB，捕获树上限为 64 MiB。忽略项、按名称识别的凭证、超限未跟踪文件在摘要中记录省略类型。已跟踪的敏感项、越界差异、子模块、嵌套仓库及不可移植路径会中止捕获。
- `.nexus/gates/ID.json` 从锁定提交读取。便携的 `sqlite-query` 门禁在新进程内用内存数据库、只读 SQL 授权器和固定用例验证查询。通用 `command` 门禁接受参数数组，例如 `{"kind":"command","argv":["python3","-I",".nexus/gates/test.py"],"timeout":30}`。将受信脚本和关键用例放在 `.nexus/gates/`，启动前会核对内容和系统沙箱。Linux 使用 bubblewrap，macOS 使用 sandbox-exec，Windows 使用通过预检的原生 Codex 沙箱。各平台实测范围见真机报告。
- 提交关闭写租约，用户审批绑定候选 SHA、契约和门禁。目标头变化会触发重建与复验。已持久化的合并意图通过带旧值的 Git 引用更新对账。集成分支被检出时，释放该工作树后可用 `task reconcile TASK` 继续。无法证明的第三个头保留现场。
- 原生进程由本次运行管理。守护进程重启时撤销旧租约，保留旧目录并从最近的稳定快照恢复。事件可按序号续读。运行记录只保留筛选后的活动、断言和摘要。

[模拟验收报告](reports/simulation.md) · [真机联调报告](reports/live.md)
