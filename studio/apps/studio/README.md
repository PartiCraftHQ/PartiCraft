# PartiCraft Studio

官方 Electron 客户端。负责项目、对话、AI 编排和三维前后处理；通过公共 HTTP API 使用独立 Solver。

在 `studio/` 工作区目录运行 `scripts/start-dev.ps1` 启动开发环境，运行 `scripts/build-windows.ps1` 构建发行包。

前端位于 src，主进程入口 main.ts，运行环境与身份适配集中在 src/tianix；MCP 和受控项目脚本统一维护于 packages/solver-mcp。
