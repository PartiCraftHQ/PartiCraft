# Tier-2 UDF 二次开发与 `unified_mpm_sdk` 后处理示例

本示例展示基于 `unified_mpm_sdk` 的自定义固体本构与结果后处理流程：
1. 编写单文件自包含 Tier-2 固体本构插件 [damage_elastic_udf.py](./damage_elastic_udf.py)（基于 `unified_mpm_sdk` 公开接口，同时兼容 `xp=np` 与 `xp=cp`）。
2. 通过 Studio MCP `compose_solver_case` 或 `validate_solver_input` 直接引用项目内路径 `"udfs/damage_elastic_udf.py"` 或预注册 `"asset:<role>"`，宿主网关自动完成安全边界校验、单文件自包含预检、资产上传绑定及 `POST /solver/v1/udf-selftests` 切线刚度/客观性自检。
3. 使用 [postprocess_udf_frame.py](./postprocess_udf_frame.py) 调用 `unified_mpm_sdk.read_compact_frame`（含 `udf_history`、`udf_history_names` 与 `as_pcbf=True`）及 `read_octree_leaves` 读取自定义内部状态变量与八叉树叶单元。

## 快速运行后处理示例（纯 CPU）

```bash
python postprocess_udf_frame.py --demo
```
