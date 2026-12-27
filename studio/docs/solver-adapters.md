# 多求解器接入（v1）

求解器接入规范见 [通用开发协议](../contracts/solver-integration/README.md)。

PartiCraft 客户端通过计算服务的 HTTP API 访问 MPM 服务和本机安装的 Abaqus、MAPDL。

## 模块职责

| 目录 | 职责 |
|---|---|
| services/compute-service | 本地安装注册、检测、输入归属、幂等提交、任务状态、资源限制、用量记录；转发 MPM 公共 API |
| packages/solver-adapter-sdk | 版本化适配器协议 |
| adapters/common | 显式有限元输入校验、网格与原生输入生成 |
| adapters/abaqus | Abaqus Standard 调用及官方 ODB Python 结果导出 |
| adapters/mapdl | MAPDL 批处理及可信 APDL 结果导出 |
| adapters/mpm | MPM Solver API 的 HTTP 客户端 |
| products/solver | MPM 求解服务 API |
| packages/solver-sdk | Python HTTP 客户端；ComputeClient 提供通用入口 |
| packages/solver-mcp | 用户已选求解器的编排、分步确认、结果展示指令 |
| apps/studio/src/compute | 输入框选择器与安装管理 |

## 适配器能力

外部有限元适配器 v1 支持 SI、小变形线弹性静力、八节点六面体/四节点四面体实体、零位移约束和节点合力。支持规则盒状网格或显式真实节点/单元网格。

字段为位移模长、节点平均等效应力。ODB/RST 保留原始结果；预览中的应力平均方式必须注明。有限元使用表面网格着色，MPM 仍用粒子；协议区分节点场和单元场，并保留表面到单元映射。

初始列表只有 MPM。用户主动点击检测后，后台查找标准安装位置与版本命令，运行隔离的微型验证输入，检查真实求解和结果读取。验证通过的安装可选择；失败安装留在管理页并显示原因。检测可取消，求解及许可等待有时限。

新对话默认 MPM，选择绑定当前对话。任务保存安装版本快照；正在运行的工具持有工作流租约时禁止切换。切换后旧审批失效，提交必须与输入校验时的软件相同。原生结果保存在该对话的 results/run-* 目录，默认预览不下载完整 ODB/RST。

## 公共 HTTP 契约

本地默认入口 `http://127.0.0.1:18788`，需要 `Authorization: Bearer <本地服务令牌>`。所有对象操作需 `X-Workspace-Id`，由注册工作目录返回。MPM 的 `/v1/*` 透明转发至独立 MPM API，保留原服务校验、归属与作业权威。

| 方法与路径 | 用途 |
|---|---|
| GET /compute/v1/installations | 已配置安装及能力 |
| POST /compute/v1/discovery | 启动有界后台检测，`paths` 可选 |
| GET /compute/v1/discovery | 检测状态 |
| POST /compute/v1/discovery/cancel | 取消检测 |
| POST /compute/v1/workspaces | 注册本地工作目录 `{path}` |
| GET /compute/v1/state | 当前工作目录模型、校验、作业索引；可带 known_revision，未改变时只返回版本号 |
| POST /compute/v1/files | 上传 `fem-solid/v1` JSON 输入 |
| POST /compute/v1/validations | `{file_id, installation_id}` 校验并产生真实模型预览 |
| POST /compute/v1/jobs | `{validation_id, idempotency_key, installation_id?}` 提交 |
| GET /compute/v1/jobs/{id} | 状态；进度不确定时 progress=null |
| POST /compute/v1/jobs/{id}/cancel | 停止当前作业进程树 |
| GET /compute/v1/jobs/{id}/results | 字段、帧和原始文件清单 |
| GET /compute/v1/jobs/{id}/frames/{index} | 当前帧的网格及真实字段 |
| GET /compute/v1/jobs/{id}/artifacts/{filename} | 显式下载原始文件，按块传输 |

所有结果和输入按工作目录检查归属；产品、运行时路径不能注册为工作区。输入校验后做内容哈希，提交时拒绝被修改的输入。

限制：请求24 MiB、节点100000、单元150000、每方向盒状网格最多100、并发2、排队最多4、厂商计算180秒、结果读取90秒。当前默认单核。扩展资源上限应同步更新能力、参数校验与测试。

## 执行方式

适配器将声明式 `fem-solid/v1` 模型转换为原生 INP / APDL 批处理输入，通过官方无 shell 启动器调用本机求解器并导出结果。

## AI 云图控制

`set_result_view(field, frame, phase)` 使用清单中的实际字段；frame 为 first、last 或0起始索引。先校验字段、材料及帧，再将命令写入当前工作流。renderer 收到后展开结果页并加载对应帧。仅在 canvas 更新后返回 displayed 回执；未打开的对话返回 pending，切回后执行。新命令覆盖旧命令，旧回执不能覆盖新版本。此操作不重新求解。

## 新增插件

1. 在 adapters 下新增独立 Python 包，实现协议的 discover / prepare / execute 与能力声明。
2. 在 compute-service 的可信 adapters.json 注册模块和类。
3. 在 sync-python-modules.py 和包依赖中登记分发包。
4. 添加无软件环境的契约/失败测试；有软件环境完成 HTTP 真实输入、校验、求解、读场与下载验收。
5. 在适配器中声明新增的物理输入格式。

## 验证命令（`studio/` 工作区目录，PowerShell）

```powershell
& .local/runtime/python/python.exe -I -X utf8 scripts/sync-python-modules.py
& .local/runtime/python/python.exe -I -X utf8 -m unittest discover -s services/compute-service/tests -v
& .local/runtime/python/python.exe -I -X utf8 scripts/qa/verify-compute-http.py
& .local/tools/node/node.exe node_modules/typescript/bin/tsc --noEmit -p apps/studio/tsconfig.json
```

前端相关测试从 apps/studio 运行：

```powershell
& ../../.local/tools/node/node.exe ../../node_modules/vitest/vitest.mjs run src/workflow/workflowStore.test.ts src/projects/projectRepository.test.ts src/acp/__tests__/studioContext.test.ts src/components/Simulation/SimulationScene.test.ts
```

使用独立的 HTTP 或 Python 客户端连接计算服务进行验证。

机器可读契约见 `contracts/compute/openapi.yaml`。
