# Tier-2 UDF 二次开发与 `unified_mpm_sdk` 后处理示例

本示例展示基于 `unified_mpm_sdk` 的自定义固体本构与结果后处理流程：
1. 编写单文件自包含 Tier-2 固体本构插件 [damage_elastic_udf.py](./damage_elastic_udf.py)（基于 `unified_mpm_sdk` 公开接口，同时兼容 `xp=np` 与 `xp=cp`）。
2. 通过 Studio MCP `compose_solver_case` 或 `validate_solver_input` 直接引用项目内路径 `"udfs/damage_elastic_udf.py"` 或预注册 `"asset:<role>"`，宿主网关自动完成安全边界校验、单文件自包含预检、资产上传绑定及 `POST /solver/v1/udf-selftests` 切线刚度/客观性自检。
3. 使用 [postprocess_udf_frame.py](./postprocess_udf_frame.py) 调用 `unified_mpm_sdk.read_compact_frame`（含 `udf_history`、`udf_history_names` 与 `as_pcbf=True`）及 `read_octree_leaves` 读取自定义内部状态变量与八叉树叶单元。

## 混凝土塑性损伤（CDP）

将 [concrete_cdp_udf.py](./concrete_cdp_udf.py) 放在算例文件旁，在 `mpm.material` 中使用以下配置。应力和模量以 Pa 为单位，`viscosity` 为 Duvaut–Lions 黏性时间（秒）。

```yaml
model: custom
density_kg_m3: 2400
E_pa: 3.0e+10
nu: 0.2
custom:
  id: concrete_cdp
  file: concrete_cdp_udf.py
  parameters: {fc_pa: 30000000, ft_pa: 3000000, viscosity: 0}
```

`fc_pa` 和 `ft_pa` 给出初始单轴屈服强度，默认 C30 示例曲线的应变坐标随强度与模量之比缩放。可在 `parameters` 下分别以 `compression` 或 `tension` 覆盖默认曲线。每张表包含等长数组 `nominal_stress`（正值）、`damage`（从零单调不减且小于 1）和从零严格递增的应变数组，受压用 `inelastic_strain`，受拉用 `cracking_strain`。换算后的塑性应变也须严格递增。

运行 `mpm-solver udf-selftest concrete_cdp_udf.py --E-pa 3e10 --nu 0.2` 检查转动客观性与一致切线。后处理中可读取拉压塑性应变 `kappa_t`、`kappa_c`，拉压损伤 `damage_t`、`damage_c` 及考虑裂缝闭合的 `damage_eff`。

## 快速运行后处理示例（纯 CPU）

```bash
python postprocess_udf_frame.py --demo
```
