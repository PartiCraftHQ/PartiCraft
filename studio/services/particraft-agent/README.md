# PartiCraft Agent

这是 PartiCraft 的独立 Agent 运行组件，采用 ACP v1 标准输入输出协议。组件从兼容 Chat Completions 的端点读取流式文本和函数调用，由宿主批准后调用会话配置的 MCP 工具。[ACP v1 协议](https://agentclientprotocol.com/protocol/v1/overview) · [MCP stdio](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports)

## 开发入口

从本目录安装到隔离的 Python 环境。启动参数指定服务商端点和模型。服务商需要认证时，由宿主通过环境变量 `PARTICRAFT_AGENT_API_KEY` 注入密钥。

```powershell
python -m pip install .
particraft-agent --base-url https://provider.example/v1 --model example-model
```

宿主发送 `initialize` 协商 ACP v1，再用 `session/new` 提供项目工作目录和 MCP stdio 配置。每个 MCP 配置指定可信的绝对程序路径、参数和显式环境变量。子进程只继承基础系统变量和会话配置，服务商密钥留在 Agent 进程。支持 MCP 2025-06-18 和 2024-11-05 的工具发现与调用。

使用 `session/prompt` 发送文本，订阅 `session/update` 获取文本分块和使用同一工具调用 ID 的状态更新。宿主通过 `session/request_permission` 返回用户选择。使用 `session/cancel` 停止当前轮，使用 `session/close` 释放会话及子进程。[ACP 提示与停止](https://agentclientprotocol.com/protocol/v1/prompt-turn) · [ACP 工具审批](https://agentclientprotocol.com/protocol/v1/tool-calls)

同轮内，同一模型工具调用 ID 复用已返回的结果。获准的调用在派发前记录检查点，收到结果后保存回执。Agent 中断后，重开会话可读取已确认的结果和仍为 `unknown` 的调用。宿主先查询实际项目状态，再决定是否继续。跨进程或跨会话的写入去重由业务工具执行。

## Windows 桌面入口

Studio 默认通过受管 Python 启动 `--websocket --state-dir <state> --studio-mcp`，并由主进程为回环 WebSocket 提供一次性连接令牌和预期来源校验。

独立入口支持配置一个兼容的 Chat Completions 模型。配置界面验证端点后保存设置，Windows DPAPI 保护可选 API 密钥。会话使用独立 SQLite 记录，保留消息和工具回执，并支持重启后查找和加载。

## 自动验证

```powershell
$env:PYTHONPATH = (Resolve-Path src).Path
python -B -m unittest discover -s tests -v
```

测试通过实际 ACP 子进程访问本地 HTTP 流和 MCP 子进程，验证文本分块、工具审批、回执、同轮去重、停止后接续、旧 MCP 版本协商和流中断。Windows 桌面传输测试覆盖令牌和来源校验、重启后查找和加载、历史会话迁移和模拟密钥加密。
