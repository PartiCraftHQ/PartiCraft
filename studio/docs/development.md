# 本地开发与构建

## 1. 环境初始化

在 `studio/` 工作区目录初始化 `.local/` 下的 Node.js、pnpm 和 Python 环境。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/bootstrap.ps1 -PreprocessingOnly
```

修改宿主 Python 包后，运行 `.\.local\runtime\python\python.exe scripts/sync-python-modules.py` 同步模块。

## 2. 启动与联调

- 运行 `scripts/start-dev.ps1` 启动桌面端，添加 `-DebugDesktop` 启用本机诊断接口。
- 用 `PARTICRAFT_UNIFIED_SOLVER_ENTRY` 指定本机 `mpm-solver.exe`，或用 `TIANIX_SOLVER_URL` 和 `TIANIX_SOLVER_KEY` 连接远程求解器。
- 桌面端默认启动 `services/particraft-agent`。在设置中启用 `externalAgent`，或配置 `PARTICRAFT_EXTERNAL_BACKEND` 和 `PARTICRAFT_SERVER_SECRET_KEY`，即可连接外部 ACP 后端。

## 3. 检查与测试

类型检查、多语言校验、单元测试和契约同步命令见[贡献指南](https://github.com/PartiCraftHQ/PartiCraft/blob/main/.github/CONTRIBUTING.md)。

## 4. 桌面构建

安装程序、前处理版本和便携包的构建步骤见 [Windows 桌面构建](release.md)。
