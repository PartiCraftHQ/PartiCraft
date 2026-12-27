# PartiCraft Studio 架构

```mermaid
flowchart LR
  Studio["apps/studio (Electron / React / Three.js)"] --> Agent["services/particraft-agent (Python ACP)"]
  Studio -. "可选外部 ACP" .-> ExternalACP["External ACP Backend"]
  Agent --> MCP["packages/solver-mcp (MCP & 项目 Python)"]
  Studio & MCP --> CAD["packages/cad-runtime (精密 CAD & MPB1)"]
  MCP --> SDK["packages/solver-sdk (公开 HTTP / 发现层)"]
  SDK --> Compute["services/compute-service (本地计算网关)"]
  Studio --> Compute
  Compute --> Adapters["adapters/* (可选外部求解器插件)"]
  Compute -- "CLI / HTTP /solver/v1" --> SolverBin["求解器服务 (mpm-solver.exe / /solver/v1)"]
  SolverBin --> Files["当前项目输入与原始结果"]
```

## 1. 模块职责

- `apps/studio` 管理 Electron 窗口、工程树、Three.js 视口和结果回放。
- `services/particraft-agent` 通过 ACP 管理会话上下文、模型调用和工具回执。
- `packages/cad-runtime` 与 `packages/preprocessing` 负责 CAD 几何处理、网格生成和粒子离散。
- `packages/solver-mcp` 与 `packages/solver-sdk` 提供 MCP 工具、项目脚本执行、求解器发现和 HTTP 客户端。
- `services/compute-service` 与 `products/solver/api` 提供本地计算网关、作业管理和 `/solver/v1` 接口。

## 2. 契约目录

- `contracts/solver_public/` 包含求解器版本、算例 Schema、SDK 和 UDF SDK。
- `contracts/host_public/` 定义宿主与桌面端共享的操作、资源句柄、工具回执和计量记录。
- `contracts/compute/` 定义求解器检测、输入校验、作业和结果查询的 HTTP 接口。

### 变更约定

1. 求解器契约新增字段须提供默认值，再同步 SDK、MCP 和桌面端。
2. 宿主契约变更后重新生成 TypeScript 和 Python 绑定，运行 `check-host-contract.cjs`。
3. 桌面文案变更时同步更新 16 份翻译文件，运行 `i18n-check.js` 和 `i18n-validate-locale.js`。
