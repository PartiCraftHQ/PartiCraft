# PartiCraft 本地开发诊断

`diagnose.cjs` 连接由 `scripts/start-dev.ps1 -DebugDesktop` 管理的现有开发会话。仅支持本机 Windows，使用仓库内 Node、Python 和 Playwright。

在源码根目录使用，每次指定一个尚不存在的输出目录。多窗口时用 `--session-id` 或唯一的 `--url-marker` 选择目标；选择不明确或进程/端口归属不符会拒绝操作。

```powershell
.local/tools/node/node.exe scripts/dev/diagnose.cjs snapshot --session-id <对话ID> --out artifacts/diagnostics/snapshot-01
.local/tools/node/node.exe scripts/dev/diagnose.cjs wait --session-id <对话ID> --seconds 3 --cursor artifacts/diagnostics/snapshot-01/cursor.json --out artifacts/diagnostics/wait-02
.local/tools/node/node.exe scripts/dev/diagnose.cjs action --session-id <对话ID> --action-file artifacts/diagnostics/action.json --seconds 2 --cursor artifacts/diagnostics/wait-02/cursor.json --out artifacts/diagnostics/action-03
```

每次保存 `report.json` 和 `cursor.json`。报告具有统一 `operationId`、开始结束时间、操作前后对话/工程/任务/模式与原生进程创建身份、推进判断、日志来源与字节游标、主进程/渲染器错误及可取得的原生画面。命令行只输出摘要和文件路径。可用 `--operation-id` 关联外部开发记录。

状态快照直接只读状态文件；不调用会调度工程任务的 `geometry.state`。原生 `ready` 缓存与实际进程核对分开报告，失效 PID、创建身份不符和非当前工程不会被当作活视图。`hostAck.results_appearance_error` 等承载诊断独立记录。

原生截图校验目标窗口归属与视口客户区范围，仅截取嵌入式原生视口区域。默认保持当前焦点；窗口未处于前台、最小化、隐藏或状态变化时报告截图不可用。`--focus` 允许前置激活目标窗口，`--no-capture` 跳过截图。

受控 action 文件使用以下一种形式，内容由开发者明确提供。

```json
{"target":"ipc","api":"geometry.command","args":["<对话工作目录>",{"action":"fit"}]}
```

```json
{"target":"renderer","expression":"(() => ({ visibility: document.visibilityState }))()"}
```

```json
{"target":"main","expression":"(() => ({ pid: process.pid }))()"}
```

`ipc` 调用已有 `window.electron` API。`main` 和 `renderer` 用于开发态表达式求值；action 的原始表达式只留在提供的文件，报告保存文件路径和 SHA256。会话 Agent 运行中时默认拒绝 action，确需并发调试时传入 `--allow-busy`。

action 默认最多等待 60 秒，可用 `--action-timeout-ms` 调低；只读状态求值为 15 秒。action 超时标记 `outcome=unknown`，应用中的异步操作可能继续，必须先核对状态，不得自动重放。

首次读取日志建立文件末尾基线，后续每次使用 `--cursor` 收集新增错误/警告及堆栈；轮转、截断和超过 256 KiB 的省略会明确标识。文件游标覆盖客户端断开后的日志变化。主进程 inspector 和 renderer 的事件只覆盖实际连接时间，不能追溯断开期间未写入日志的事件。

离线定向验证（不连接应用）：

```powershell
.local/tools/node/node.exe --test scripts/dev/diagnose.test.cjs
.local/tools/python-builder/python.exe scripts/dev/test_diagnostic_capture.py
```
