# Linkgent 本地开发交接

交接日期为 2026-11-28。代码基线是 `main` 上的 **v0.3.0**，提交 `bda9256`。Windows 示例假设两个启动脚本和 `linkgent` 子目录都在 `D:\Linkgent`。本地接手的第一项是修正升级时的启动提示，随后用本人已登录的客户端验证真实对话与双向交接。[基线提交](https://github.com/qing1huan/Linkgent/commit/bda925645ae9ff171b46e37a787b0a0ef021fd73)

## 先打开本机工作台

现场报错是 `OLD_DAEMON`，后面跟着 `Could not start Linkgent ... or install Python 3.11+`。第一行由已经运行的 Python 启动器返回。新版启动器连接到了旧后台，旧后台的工作台协议与新版不匹配。第二行来自 Windows 批处理共用的失败提示。

保存正在进行的工作，按任意键关掉报错窗口。按 **Win + R**，输入 `cmd` 并回车，在命令提示符里运行下面这一行。停止操作会结束该工作台的活动任务和下载。

```bat
call "D:\Linkgent\Stop-Linkgent.cmd" --json && call "D:\Linkgent\Linkgent.cmd"
```

第一步成功会显示 `"stopped": true`，随后启动器打开浏览器。页面左下角应显示 **Linkgent 0.3.0**。如果仍报错，可在同一个命令提示符分别运行两个脚本，记录停止脚本的输出，并核对两次使用的目录。若设置过 `LINKGENT_DATA`，两次应指向同一处。

程序文件可以直接在 `D:\Linkgent` 的 ZIP 解压目录中编辑。Windows 默认把任务数据库 `state.sqlite3` 和会话目录 `studio\conversations` 放在 `%LOCALAPPDATA%\Linkgent`。更新程序时保留这个数据目录。如需 Git 提交历史，可另外克隆到 `D:\Linkgent-dev`。

## 第一个本地改动

| 入口 | 当前行为 |
| --- | --- |
| [Linkgent.cmd](Linkgent.cmd) | `run_py`、`run_python`、`run_managed` 在应用返回非零时都跳到 `:failed`。准备 Python 运行时失败也跳到这里，因此两类错误共用了安装提示。 |
| [linkgent/cli.py](linkgent/cli.py) | `main()` 的 `studio` 分支调用 `studio-open` 并检查 `studioProtocol`。字段不匹配，或旧服务不识别该命令时，返回 `OLD_DAEMON`。 |
| [Stop-Linkgent.cmd](Stop-Linkgent.cmd) 和 [linkgent/ipc.py](linkgent/ipc.py) | 停止脚本调用 `studio --stop`。现成的 `stop_daemon()` 通过本机认证通道发送 `_shutdown`，并等待该数据目录的服务锁释放。v0.3.0 的 `STUDIO_PROTOCOL` 为 2。 |

**建议的最小修复**是让运行时准备失败显示 Python 相关提示，让应用启动失败保留其具体原因。遇到 `OLD_DAEMON` 时直接用中文告诉用户如何停止旧版并重开。若要支持在原窗口一键重启，应先说明会中断活动工作，并在用户选择重启后复用 `stop_daemon()`。这项改进在交接时仍是待办。

**回归场景**可用 v0.2.1（`01b685d`）和 v0.3.0（`bda9256`）两个独立目录复现。在单独的 PowerShell 窗口先为这次验证设置一个临时数据目录，再依次运行两个版本的启动器。

```powershell
$env:LINKGENT_DATA = Join-Path $env:TEMP ("Linkgent-upgrade-" + [guid]::NewGuid().ToString("N"))
```

先运行 0.2.1 的 `Linkgent.cmd`，保持其后台运行，再运行 0.3.0 的 `Linkgent.cmd`，应复现 `OLD_DAEMON`。用新版停止脚本关闭旧后台后，验证新版能启动、再次打开能复用同一工作台。另在测试环境模拟一次 Python 运行时准备失败，确认提示指向正确原因。最后在同一个 PowerShell 窗口运行新版停止脚本结束测试。

## 改其他功能时从哪里入手

| 要改的功能 | 入口与调用关系 |
| --- | --- |
| 中央对话区、模型菜单、iOS 风格和深色模式 | [页面结构](linkgent/web/index.html) · [样式](linkgent/web/app.css) · [交互](linkgent/web/app.js)。前端是原生 HTML、CSS、JavaScript，由本机服务直接提供。修改前端后可从启动器打开页面刷新查看。 |
| 桌面客户端探测与账号连接 | [native.py](linkgent/native.py) 查找桌面内置 Codex、独立 CLI 和 Antigravity。[accounts.py](linkgent/accounts.py) 管理检测、官方授权和安装取消。ChatGPT 登录状态来自官方 `account/read`。 |
| 切换模型、续聊、生成中补充 | [studio.py](linkgent/studio.py) 接收 `chat/send`、`chat/steer`、`chat/stop`。[provider.py](linkgent/provider.py) 通过 `model/list` 读取当前账号可见模型。[conversations.py](linkgent/conversations.py) 启动或恢复原生线程，把所选模型传给回合，用 `turn/steer` 向当前回复补充说明。 |
| 仓库任务与双向交接 | [studio_tasks.py](linkgent/studio_tasks.py) 把页面需求转成任务契约。[core.py](linkgent/core.py) 管理任务、租约、交接和审查，[gates.py](linkgent/gates.py) 执行独立验收。Antigravity 在 Google 官方客户端选模型和编辑，回到 Linkgent 预览并确认返回快照。批准的候选进入本地 `linkgent/integration` 分支。 |

修改 Python 后台后，停止并重开工作台，再验证运行效果。项目最初的两份设计材料是用户另行提供的 `Linkgent-Architecture.md` 和 `Linkgent-Development.md`。本次交接的实现和测试状态以以上代码基线为准。

## 已验证与待验证

| 范围 | 截至 v0.3.0 的结果 |
| --- | --- |
| 模拟测试 | Linux 完整套件 **46 项通过**。M0–M2 已覆盖探测、本地执行闭环、快照交接与故障恢复。Codex → Antigravity 和反向的测试仓库演练均到达 `DONE`，**2/2**。浏览器用例覆盖模型切换、中途补充、刷新恢复和手机深色模式。[模拟报告](reports/simulation.md) |
| 启动兼容性 | GitHub 的 Windows、macOS、Ubuntu 均通过启动、重开、工作台协议测试与官方 Codex 安装及登录握手检查。Windows 还测了 PATH 中没有 Python 时的首次启动。[三平台运行记录](https://github.com/qing1huan/Linkgent/actions/runs/46125551935) |
| M3 原生联调 | Linux 开发机通过官方 Codex 0.172.0 读到 **11 个模型**，同一原生线程确认了两次模型选择，服务也确认了中途补充请求。生成正文时两次均返回 `AUTH_REQUIRED`，真实文本回复 **0 条**。该机的个人套餐及仓库执行沙箱仍待验证。[真机报告](reports/live.md) |
| M4 真实双向交接 | 开发机缺少官方 Antigravity 桌面客户端。真实订阅下 Codex → Antigravity 和 Antigravity → Codex 的完整验收均待用户本机验证，当前 **0/2**。[真机报告](reports/live.md) |

## 在 Windows 复跑

在源码根目录打开 PowerShell。以下开发命令使用 Python 3.11+ 和 Git。也可用现有的 `python.exe` 运行相同的脚本。

```powershell
py -3 tests\smoke_launcher.py
py -3 -m unittest discover -v
$sim = Join-Path $env:TEMP ("Linkgent-sim-" + [guid]::NewGuid().ToString("N"))
py -3 examples\rehearse.py --out $sim
```

演练结果在本次输出目录的 `simulation.json`。要单独检查工作台可运行 `py -3 -m unittest tests.test_studio -v`。改界面时还可运行 `tests/browser_studio.py`，这项测试使用开发环境中的 Playwright 和 Chromium。

**在本机验证真实订阅时**，先在工作台用本人账号取得一条真实文字回复，再在同一会话换模型追问。仓库任务先运行 `py -3 -m linkgent doctor --json` 核对订阅与沙箱，然后用 `examples/live.py prepare` 在新目录准备两个同基线的测试仓库。按两个方向分别记录交接编号、返回摘要、门禁结果和获批候选 SHA，在 `live.json` 与真机报告中更新实测结果。[完整命令与人工交接步骤](README.md#在同一台设备验证真实订阅)

## 给本地 agent 的开工消息

> 请读取根目录的 HANDOFF.md，从 Windows 升级报错 OLD_DAEMON 入手。在临时数据目录复现，修正提示，并验证旧版停止后能打开新版、重复打开能复用同一服务。告诉我改了哪些文件，以及实际跑过哪些测试。需要我在 ChatGPT 或 Antigravity 官方界面登录、编辑或确认时，请指出具体操作。模拟结果和真实订阅结果分别记录。
