# PartiCraft 独立前处理数据

基于 NumPy 的结构化背景网格与物质点离散数据包；`export.py` 内的可选 VTK 导出函数仅在调用时加载 VTK。

## 普通 Python 接口

- `build_axis(lower, upper, spacing=...)`：间距参数为最大单元长度，均匀分配到两个端点，实际间距可略小。
- `build_axis(lower, upper, nodes=...)`：保留明确给出的递增节点，校验端点。
- `build_axis(lower, upper, fine_windows=..., fine_spacing=..., coarse_spacing=..., max_growth=1.3)`：连续尺寸场按度量积分等分。窗口之间、窗口到端点均平滑过渡，相邻单元宽度比不超过给定值。完整位于细窗口内的单元不超过细间距，粗间距也是上界。`max_growth=1` 要求全轴等间距。
- `generate_discretization(output_dir, axes, classifier=None, *, source, particles_per_axis=(2,2,2), exact_volume=None, chunk_size=65536, preview_points=50000, preview_edges=50000, progress=None, cancelled=None, method=None)`：写独立版本并返回清单。`axes` 是 x/y/z 到节点数组的映射。显示缓存默认最多采样 50000 个粒子和 50000 条网格边；完整工程数组不减少。显式 `None` 可生成全量缓存。纯网格阶段使用 `particles_per_axis=None`，不调用任何几何分类器。生成前估算候选规模、流式峰值内存和临时磁盘，资源不足时在分类前停止并给出诊断；大任务在进度和清单中提供提醒。
- `classifier(points_m)`：输入为 SI 米制的 N×3 数组，返回长度 N 的布尔数组。分类方法由调用者明确提供。
- `progress(event)` 每个分类块都会收到进度；`cancelled()` 返回真时抛出 `GenerationCancelled`。取消或失败不会发布有效清单。
- `export_vtk(manifest_path, output_dir=None)`：输出全量 VTR 背景网格及可选 VTP 粒子，供支持 VTK 的第三方软件读取。

## 数据清单

`manifest.json` 的 `schema_version` 为 `particraft-discretization/v1`，`units` 为 `m`。源身份 `source` 由上层提供并原样保留，包括原生文件版本、文档/对象及稳定形状身份。源身份冻结、源文件校验、任务状态和几何分类器的建立由上层负责。

`method` 记录调用者提供的实际分类方法、容差及单位等信息。未提供方法时，填充清单标记 `containment=caller_supplied`；纯网格标记 `not_performed`。同时记录中心积分规则及不做全局体积重标定的标记。

- `grid.axes` 引用 x/y/z 三份 float64 节点 NPY；`cell_counts` 顺序为 nx/ny/nz；`cell_count`、`node_count`、`bounds` 给出背景网格信息。单元 ID 为 `(k*ny+j)*nx+i`，即 x 最快；按 C-order 重排时数组形状为 `(nz,ny,nx)`。
- `particles` 在纯网格模式为 null。填充后引用 `positions.npy` 和 `sizes.npy`（float64 N×3）、`volumes.npy`（float64 N）、`cell_ids.npy`（int64 N）；记录实际保留点数与候选点数。`active_cell_ids.npy` 和 `occupancy_counts.npy` 为配对 int64 数组，记录各非空格保留的粒子中心数量。
- `preview` 引用粒子坐标和完整数据行号，以及网格坐标、连线索引。坐标为 float64 SI 米，索引为 int64。默认最多各采样 50000 个粒子与 50000 条网格边，沿全域索引均匀采样，不改变完整数据。纯网格阶段粒子文件为 null、计数为零。
- `validation` 的精确源体积、粒子代表体积和绝对误差均为 m³，相对误差无单位（显示百分数时乘 100）；源体积未提供时误差为 null。
- `field_units` 逐字段声明量纲，包括路径所引用数组内容的单位：坐标、尺寸及显示缓存为 m，粒子体积和绝对体积误差为 m³，`1` 表示无单位。`source` 元数据由调用者原样保留，不受这一数组单位声明覆盖。

从原生毫米转换时，长度乘 10⁻³、面积乘 10⁻⁶、体积乘 10⁻⁹；例如 125 mm³ = 1.25×10⁻⁷ m³。显示回毫米视口只转换显示坐标，不再缩放工程数组或模型。粒子生成发布新的网格+粒子清单，原网格清单仍不含粒子，不能用原清单的名称代替新成果身份。

粒子位于各单元等分子格中心，其体积为当地单元体积除以每格候选点数。外点舍弃后，代表体积是中心积分近似。

全量数组按分类块追加临时二进制数据，再分块写可 mmap 的 NPY。任务完成前只存在临时文件；清单最后发布。数值必须可由 float64 和 int64 文件格式表示。
