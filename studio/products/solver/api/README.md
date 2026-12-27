# 历史结果读取兼容层

`legacy_results`、`result_frames` 和 `pointcloud` 提供历史结果的只读访问。点云预览格式见 [POINTCLOUD.md](POINTCLOUD.md)。

新计算通过 `tianix_solver_sdk.integration.SolverIntegrationClient` 调用 `/solver/v1`。独立 MPM 服务提供能力发现、profile/schema、资产管理、输入校验、幂等提交、事件、取消和结果查询。

桌面计算网关 `services/compute-service` 转发公共协议，并将工作区、校验和作业标识关联到本地工程。`/v1/jobs` 提供作业列表、详情、结果和显示帧的兼容读取。网关根据结果清单和点集预览生成显示副本。
