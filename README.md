# Linkgent

Linkgent 是一个在本机运行的 Agent 工作台。打开以后，可以用自己的 ChatGPT 账号和 Codex 连续对话，也可以选一个 Git 仓库，让 Codex 和官方 Antigravity 接着完成同一项任务。

## 下载并打开工作台

```sh
git clone https://github.com/qing1huan/Linkgent.git
cd Linkgent
```

也可以在 GitHub 点 **Code → Download ZIP**，解压到本机。已有克隆可在项目目录运行 `git pull --ff-only`。

| 系统 | 打开方式 |
| --- | --- |
| Windows | 在项目目录双击 **Linkgent.cmd** |
| macOS | 在 Finder 中双击 **Linkgent.command** |
| Linux | 在项目目录运行 `./Linkgent.command` |

启动器会在默认浏览器打开本机工作台。已有 Python 3.11+ 时直接使用，缺少时会在首次启动下载并校验 uv，再安装当前用户专用的 Python 3.12。使用源码和日常对话无需安装 Node.js 或运行 pip。仓库任务还需要 Git。

### 首次连接账号

1. 打开侧栏 **账号连接**。Linkgent 会检测新版 ChatGPT 桌面应用内的 Codex 以及本机独立 CLI，并通过官方接口读取已有登录。显示 **已登录** 时点 **使用当前账号**。若显示 **待登录**，点 **使用 ChatGPT 登录** 在官方页面授权。若显示 **未找到运行程序**，可先打开桌面应用里的 Codex，回到 Linkgent 点 **重新检测**。需要独立运行程序时可选 **下载独立 Codex**，下载期间可点 **停止下载**。
2. 在 Antigravity 卡片点 **打开客户端登录**，在 Google 官方客户端完成登录，再回到 Linkgent 点 **我已在客户端登录**。首次安装可从卡片打开官方下载页，已有安装也可手动指定位置。工作台显示的是你对该设备登录状态的确认。
3. 打开 **工作台 → 对话**，在中央输入框选择 **ChatGPT**。旁边的 **模型** 菜单读取本机官方 Codex 为当前账号提供的列表。按 **Enter** 发送，**Shift + Enter** 换行。可在同一会话的下一回合切换模型。生成中可以输入新说明并点 **补充**，也可以点方形按钮停止生成。刷新页面会回到当前对话，其他历史保存在侧栏。选择 **Antigravity** 会打开官方客户端，需求可一键复制，模型在客户端内选择。

### 用自己的仓库工作

在 **仓库任务** 中选择或输入已有提交的 Git 目录，点 **读取**，填写需求，选择已有验收或输入项目的验收命令。可展开设置允许改动的路径。选择 ChatGPT 后可指定本次 Codex 任务的模型，点 **启动任务**。从交接恢复执行时会继续使用为任务选定的模型。选择 Antigravity 后点 **创建并打开**。Codex 自动执行会检查个人订阅和本机沙箱，界面会显示阻塞原因以及可用的接续操作。

- **Codex → Antigravity**，点 **交给 Antigravity**。工作台打开独立副本，你可以复制交接说明，在官方客户端继续编辑。
- **Antigravity → Codex**，保存并停止编辑后，点 **预览并交回 → 交回并启动 Codex**。也可以选 **交回并验收**，直接验证当前改动。
- 验收通过后点 **审查候选改动**。批准所见提交后，成果进入本地分支 `linkgent/integration`。原工作目录中尚未提交的改动会保留。

账号凭证由两个官方客户端管理。Linkgent 的会话入口只监听本机回环地址。重新打开启动器会连接已有工作台。Windows 上双击 **Stop-Linkgent.cmd** 可关闭本地工作台及其活动任务，再双击 **Linkgent.cmd** 即可重开。从 0.2.0 更新时，新解压目录里的 **Stop-Linkgent.cmd** 也可以停止旧后台。macOS 和 Linux 可运行 `./Linkgent.command --stop`。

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
