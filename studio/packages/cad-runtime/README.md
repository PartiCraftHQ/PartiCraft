# PartiCraft 精确建模运行时

独立 Python 进程使用 OCCT 构造、校验和测量实体。几何以毫米计，显示三角网格保留与精确拓扑面的映射。文档保存参数、特征、实例、修订和操作身份。支持基本体、草图、布尔、拉伸、旋转、放样、折线路径扫掠、变换、圆角、倒角、平面推拉和参数化装配实例。约束草图支持线段与圆，以及自由度、冗余和冲突诊断。

## 在 Studio 中试用

在 `studio/` 工作区目录运行 `scripts/bootstrap.ps1 -PreprocessingOnly`，再通过 `scripts/start-dev.ps1` 启动 Studio。打开项目中的对话并展开右侧前处理区，即可创建、修改精确模型。导入和导出入口支持 STEP、IGES 和 BRep。旧工程在验证一致的情况下保留已支持的特征语义，其他类型在回执中标明几何保留范围。支持从保存的闭合实体生成正交网格、内部粒子和 Gmsh 四面体网格。

Windows x64 开发用 OCP 包和校验值在 `packaging/windows/cad-runtime.lock` 中。[锁定版本的 OCP 包](https://pypi.org/project/cadquery-ocp-novtk/8.0.1.1.0/) · [OCP 绑定源码](https://github.com/CadQuery/OCP) · [构建配置](https://github.com/CadQuery/ocp-build-system)

## 工作进程接口

使用受管 Python 执行 `python -I -B -X utf8 -m particraft_cad <对话目录>`。进程从标准输入读取一条 UTF-8 JSON 请求，在标准输出返回一条 JSON 回执。调用 `capabilities` 查询操作及尺寸单位。创建和修改要求 UUID 操作 ID，重试同一次请求时复用该 ID。移动面还要提交文档 ID、面 ID 和预期修订。对特征模型，先选中 `movable_face_ids` 中的当前平面。正距离沿外法线增加材料，负距离向内移除材料。引擎会校验平移后的完整轮廓和体积，偏移失效时保留原修订。重读文档可核对修订与精确测量值。工作区状态接口可查询文档和当前有效选面。

复杂形体可用项目 Python 和 OCP 的精确几何 API 构造，再调用 `particraft_cad.sdk.publish_shape(shape, operation_id=...)` 发布到当前项目。传入文档 ID 与预期修订后可追加脚本生成的特征。用 `open_shape(document_id, expected_revision=...)` 读取已保存的精确形体。

## 回归

用已准备好的受管 Python 从此目录运行 `python -B -m unittest discover -s tests -v`。回归覆盖解析体积、拓扑映射、保存重开、并发冲突、重复操作、特征重算、约束诊断、格式往返、离散和几何发布。
