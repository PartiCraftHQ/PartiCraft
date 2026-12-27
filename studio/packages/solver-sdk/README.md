# 公共求解协议客户端

`integration.SolverIntegrationClient` 实现 `/solver/v1` 的能力发现、工作区、流式资产、精确校验、幂等提交、权威状态、命令、增量事件、结果清单与协商预览。通过公共 HTTP 接口访问求解服务并透传完整配置参数。

调用方保存服务发现得到的完整求解器身份和 profile 摘要，并原样提交校验封套。HTTP 200 的无效校验仍是无效；`cancel_requested` 仍需查询到终态。`SolverIntegrationError` 保留状态码、错误码、详细原因与可重试声明，不自动改变工况重试。

资产上传核对原始字节摘要及长度；下载使用临时文件并校验 SHA-256 后才替换目标。`artifact_json` 校验公共资产引用的摘要，适用于完整规则与外置样本索引。预览预算只控制显示副本，原始资产保持完整。

旧 `SolverApiClient` 和 `ComputeClient` 保留既有调用标识用于历史结果及外部有限元工具兼容。
