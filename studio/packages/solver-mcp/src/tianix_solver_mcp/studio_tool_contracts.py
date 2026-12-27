"""Public Studio tool contracts and solver-independent discovery groups."""
from __future__ import annotations

from . import native_import
from . import integration_tools
from . import engineering
from . import numeric_expressions
from .environment_tools import ENVIRONMENT_TOOLS, ENVIRONMENT_TOOL_NAMES
from .web_tools import WEB_TOOLS, WEB_TOOL_NAMES


def schema(properties, required=()):
    return {'type': 'object', 'properties': properties, 'required': list(required), 'additionalProperties': False}


NUMERIC_TOOLS = [(numeric_expressions.TOOL_NAME, numeric_expressions.DESCRIPTION, numeric_expressions.INPUT_SCHEMA)]
NUMERIC_TOOL_NAMES = frozenset(name for name, _, _ in NUMERIC_TOOLS)


NATIVE_GEOMETRY_TOOLS = [
    ('set_motion_preview', '控制当前已显示的独立运动预览：frame选择first、last或从0开始的帧；playing控制播放/暂停。只读取给定位姿，不生成物质点或提交作业。', schema({
        'frame': {'oneOf': [{'type': 'integer', 'minimum': 0}, {'type': 'string', 'enum': ['first', 'last']}]},
        'playing': {'type': 'boolean'},
    })),
    ('show_motion_preview', '在原生视口独立播放刚体运动学轨迹，不需要物质点、背景网格或求解作业。读取项目内particraft-motion-preview/v1展示包；完整外观与接触离散独立。', schema({
        'appearance_path': {'type': 'string'},
    }, ['appearance_path'])),
    ('get_geometry_environment', '读取可用原生几何软件、运行环境、完整API和技术文档入口。', schema({})),
    ('import_native_geometry', '将真实STEP、IGES或BREP附件导入新的原生文档；默认保留装配层级和零件名，不修复或简化几何。source_path或source_ref二选一；保留主文件快照与SHA。返回异步任务、真实对象数量、原生文件和可读取的完整对象回执；不提交求解。外部依赖文件不包含在主文件快照内。完整原生Python接口仍可用。', schema({
        'source_path': {'type': 'string', 'description': '当前项目文件或用户已选择附件的真实路径。'},
        'source_ref': {'type': 'object', 'properties': {'path': {'type': 'string'}, 'sha256': {'type': 'string', 'pattern': '^[0-9a-fA-F]{64}$'}}, 'required': ['path'], 'additionalProperties': False},
        'title': {'type': 'string'},
        'preserve_assembly': {'type': 'boolean', 'default': True, 'description': 'STEP/IGES默认保留原生产品结构；false明确选择平坦导入。'},
        'wait_seconds': {'type': 'number', 'minimum': 0, 'maximum': 30, 'default': 0},
        'detail': {'type': 'string', 'enum': ['summary', 'full'], 'default': 'summary'},
    })),
    ('run_native_geometry', '在当前项目运行完整原生Python几何脚本。坐标与长度为毫米。已知API时直接调用，把同一建模操作的相关特征集中在一个脚本。任务结束自动保存并发布几何文档，使用回执核对实际几何；只有需要可见检查点时才调用publish(label)。返回任务、日志和产物，不自动离散或提交求解。', schema({
        'source': {'type': 'string', 'description': '一次提交完整、可执行的原生Python源码。顶层语句从第1列开始，按代码块缩进，勿提交草稿或占位语句。校验面引用使用native_document_source(doc)的原始路径和sha256，doc.FileName可能是隔离副本。引用版本不一致时先核验实际子面或请用户重新选面。与source_path二选一。'},
        'source_path': {'type': 'string', 'description': '原生Python源文件路径，与source二选一。'},
        'provider': {'type': 'string', 'default': 'native'},
        'title': {'type': 'string', 'description': '模型/任务名称，不改变脚本参数。'},
        'wait_seconds': {'type': 'number', 'minimum': 0, 'maximum': 30, 'default': 3},
        'detail': {'type': 'string', 'enum': ['summary', 'full'], 'default': 'summary', 'description': 'summary为文件、数量、任务状态与阶段摘要；full包含完整当前对象和原始任务。'},
    })),
    ('get_geometry_task', '查询原生任务、阶段与文件来源。运行中默认等待最多20秒，完成立即返回；可设wait_seconds=0即时查询，超时仍在运行不代表失败，不要重复提交同一脚本。默认summary返回数量、文件和错误摘要；detail=full返回完整当前对象、参数和检查点。full_task_path提供原始任务，导入操作另有完整对象回执。', schema({'task_id': {'type': 'string'}, 'wait_seconds': {'type': 'number', 'minimum': 0, 'maximum': 30, 'default': 20}, 'detail': {'type': 'string', 'enum': ['summary', 'full'], 'default': 'summary'}})),
    ('read_model_receipt', '限量读取当前对话的原生几何、离散清单或 Gmsh 网格字段，支持标准 JSON pointer、数量及分页。优先定位具体对象、分组或警告；大子项返回可继续读取的 pointer。翻页传回 revision，来源变化时从首段重新读取。', schema({
        'source': {'type': 'string', 'enum': ['document', 'task', 'references', 'selected_references', 'discretization', 'gmsh_mesh']},
        'task_id': {'type': 'string', 'description': '原生任务 ID，省略时读取当前项目原生状态。'},
        'manifest_path': {'type': 'string', 'description': '当前对话离散清单路径；gmsh_mesh 用 models/ 下真实 .mesh.json 路径。'},
        'pointer': {'type': 'string', 'maxLength': 512, 'description': '例如 /documents/0/features、/operation_result 或 /grid。空值列出根目录。'},
        'offset': {'type': 'integer', 'minimum': 0},
        'limit': {'type': 'integer', 'minimum': 1, 'maximum': 32},
        'expected_revision': {'type': 'string', 'pattern': '^[0-9a-f]{64}$'},
    }, ['source'])),
    ('get_engineering_context', '一次读取当前工程的原生文档、对象引用、单位、已保存产物与版本，以及当前工作流阶段。只读取工程状态；完整对象、测量或任务细节按需查询。', schema({})),
    ('cancel_geometry_task', '请求中断当前原生任务；已保存原生文件保留。', schema({'task_id': {'type': 'string'}})),
    ('set_workspace_mode', '在同一原生视口切换pre/post，保留各自相机、结果场与帧。返回实际切换状态，pending表示尚未完成；不建模或求解。', schema({'mode': {'type': 'string', 'enum': ['pre', 'post']}}, ['mode'])),
]
NATIVE_GEOMETRY_TOOL_NAMES = frozenset(name for name, _, _ in NATIVE_GEOMETRY_TOOLS)

# Retired from discovery and dispatch. Legacy implementations remain only for
# opening/migrating persisted assets, not as new modeling operations.
RETIRED_GEOMETRY_TOOLS = {'create_cad_feature_graph', 'edit_cad_feature_graph',
                          'load_cad_feature_graph', 'select_cad_topology', 'run_project_script',
                          'transform_geometry', 'create_region', 'get_region', 'show_region',
                          'prepare_particles', 'set_surface_boundary'}


PROJECT_PYTHON_TOOLS = [
    ('run_project_python', '在项目工作目录运行完整 Python（无文件沙箱，不继承 API 密钥）；source/source_path 二选一。', schema({
        'idempotency_key': {'type': 'string', 'minLength': 1},
        'follow_up': {'type': 'string', 'minLength': 1, 'maxLength': 6000},
        'source': {'type': 'string'},
        'source_path': {'type': 'string'},
        'title': {'type': 'string'},
        'wait_seconds': {'type': 'number', 'minimum': 0, 'maximum': 30, 'default': 3},
    })),
    ('get_project_python_task', '查询本对话 Python 任务状态与增量日志（wait_seconds=0 仅查一次）。', schema({
        'task_id': {'type': 'string'},
        'wait_seconds': {'type': 'number', 'minimum': 0, 'maximum': 30},
        'since_seq': {'type': 'integer', 'minimum': 0},
        'log_offset': {'type': 'integer', 'minimum': 0},
        'include_static': {'type': 'boolean'},
        'follow_up': {'type': 'string', 'minLength': 1, 'maxLength': 6000},
        'cancel_follow_up': {'type': 'boolean'},
    })),
    ('cancel_project_python_task', '取消指定 Python 任务及子进程树。', schema({'task_id': {'type': 'string'}})),
]
PROJECT_PYTHON_TOOL_NAMES = frozenset(name for name, _, _ in PROJECT_PYTHON_TOOLS)

_AXIS_SCHEMA = schema({
    'spacing': {'type': 'number', 'exclusiveMinimum': 0},
    'nodes': {'type': 'array', 'items': {'type': 'number'}, 'minItems': 2},
    'fine_windows': {'type': 'array', 'items': {'type': 'array', 'items': {'type': 'number'}, 'minItems': 2, 'maxItems': 2}},
    'fine_spacing': {'type': 'number', 'exclusiveMinimum': 0},
    'coarse_spacing': {'type': 'number', 'exclusiveMinimum': 0},
    'max_growth': {'type': 'number', 'minimum': 1, 'default': 1.3},
})
DISCRETIZATION_TOOLS = [
    ('create_cartesian_grid', '对已保存原生实体（闭合BRep或无自交闭合三角网格）生成轴向渐变正交背景六面体网格。各轴支持spacing、nodes或fine_windows/fine_spacing/coarse_spacing/max_growth。bounds缺省为实体范围；输入长度按units，产物为米。返回可查询取消的后台任务、完整轴数组及独立显示缓存；默认显示最多50000条网格边，完整工程数据不减少。生成前检查内存与磁盘；不提交求解。', schema({
        'source_document': {'type': 'string'}, 'source_objects': {'type': 'array', 'items': {'type': 'string'}, 'minItems': 1},
        'units': {'type': 'string', 'enum': ['m', 'cm', 'mm'], 'default': 'm'},
        'spacing': {'type': 'number', 'exclusiveMinimum': 0},
        'bounds': {'type': 'array', 'description': '两个XYZ角点：[[xmin,ymin,zmin],[xmax,ymax,zmax]]，不是三个轴区间。长度按units（默认m），各轴上界须大于下界。例如units=mm时可写[[-10,0,5],[70,40,25]]。覆盖整个源实体时省略本参数即可。', 'items': {'type': 'array', 'items': {'type': 'number'}, 'minItems': 3, 'maxItems': 3}, 'minItems': 2, 'maxItems': 2},
        'axes': schema({axis: _AXIS_SCHEMA for axis in ('x', 'y', 'z')}),
        'title': {'type': 'string'}, 'wait_seconds': {'type': 'number', 'minimum': 0, 'maximum': 30, 'default': 3},
    })),
    ('fill_geometry_particles', '在已有正交网格的封闭BRep或原生闭合三角网格内部生成粒子，孔洞和外部不填充。若任务是查看统一MPM YAML中已有的固相和液相初始分布，使用show_solver_input_preview的input_path。source_document/source_objects可选择独立目标，缺省沿用网格来源。particles_per_axis为各轴候选数，每粒子体积为所在单元体积/候选数。返回新的网格+粒子清单，原网格清单不增加粒子；显示粒子应引用新清单。坐标/尺寸为m，体积及绝对体积误差为m³，相对误差无单位。后台全量判定；返回完整数组、体积误差与独立显示缓存，默认显示最多50000个粒子与网格边，完整数组和原网格轴不减少。生成前估算候选数、内存、磁盘并报告大任务提醒。', schema({
        'grid_manifest': {'type': 'string'},
        'source_document': {'type': 'string'}, 'source_objects': {'type': 'array', 'items': {'type': 'string'}, 'minItems': 1},
        'particles_per_axis': {'type': 'array', 'items': {'type': 'integer', 'minimum': 1}, 'minItems': 3, 'maxItems': 3, 'default': [2, 2, 2]},
        'title': {'type': 'string'}, 'wait_seconds': {'type': 'number', 'minimum': 0, 'maximum': 30, 'default': 3},
    }, ['grid_manifest'])),
    ('get_discretization_task', '查询当前对话网格/粒子后台任务的状态、进度、错误及产物。wait_seconds默认20、范围0–30秒，到终态或等待到期返回；不会启动新任务。', schema({'task_id': {'type': 'string'}, 'wait_seconds': {'type': 'number', 'minimum': 0, 'maximum': 30, 'default': 20}})),
    ('resume_discretization_task', '仅在用户明确同意后，恢复资源不足而等待的同一离散任务。monitor_when_available=true表示每5秒监测实际内存与磁盘，资源足够后继续；false表示仅检查一次。原生重型进程在等待时已退出，原精度、冻结输入和任务身份保留，可随时取消；来源模型、网格或冻结请求变化时拒绝恢复。不会重放任意脚本、建模修改或未知失败。资源等待回执有needs_resource_confirmation时应先询问用户，不要循环查询或重新生成。', schema({'task_id': {'type': 'string'}, 'monitor_when_available': {'type': 'boolean'}}, ['task_id', 'monitor_when_available'])),
    ('cancel_discretization_task', '取消指定离散任务及其拥有的后台几何进程，保留原几何、旧离散和已完成产物；不关闭当前视口。', schema({'task_id': {'type': 'string'}})),
    ('show_discretization', '仅在用户明确要求查看网格或粒子时，在前处理视口打开指定离散清单图层（默认隐藏）。', schema({
        'manifest_path': {'type': 'string'},
        'layers': schema({'geometry': {'type': 'boolean'}, 'grid': {'type': 'boolean'}, 'particles': {'type': 'boolean'},
                          'solid_particles': {'type': 'boolean'}, 'fluid_particles': {'type': 'boolean'}}),
    }, ['manifest_path'])),
]
DISCRETIZATION_TOOL_NAMES = frozenset(name for name, _, _ in DISCRETIZATION_TOOLS)

# Reading the current desktop state or capturing an already displayed model /
# result does not require a solver workspace registration. The authenticated
# conversation boundary still applies to these local desktop operations.
SOLVER_INDEPENDENT_TOOL_NAMES = (NUMERIC_TOOL_NAMES | PROJECT_PYTHON_TOOL_NAMES | NATIVE_GEOMETRY_TOOL_NAMES | DISCRETIZATION_TOOL_NAMES
                                 | ENVIRONMENT_TOOL_NAMES | WEB_TOOL_NAMES | integration_tools.ALL_NAMES | engineering.NAMES | native_import.NAMES | {'capture_view', 'get_workflow', 'find_project_conversations', 'interpret_user_request', 'cancel_result_export', 'get_result_export'})


EXTRA_TOOLS = [
    ('create_cad_feature_graph', '已退役的旧几何入口；现有资产兼容代码保留。', schema({'model': {'type': 'object', 'description': 'particraft-feature/v1 特征图，包含 schema_version、units、可选 frames/coordinate_systems、features、mesh_controls 和可选 result/named_regions；import_cad 的 repair 支持 heal 或 deduplicate，后者必须作为第一个几何节点并需要 confirmed=true'}, 'title': {'type': 'string', 'maxLength': 100}, 'mesh_size': {'type': 'number', 'exclusiveMinimum': 0, 'description': 'Abaqus 体网格尺寸，使用模型单位，默认 0.01'}, 'algorithm3d': {'type': 'integer', 'minimum': 1, 'maximum': 10, 'description': 'Gmsh 三维网格算法编号，默认 1'}, 'element_order': {'type': 'integer', 'enum': [1, 2]}, 'optimize': {'type': 'boolean', 'default': True, 'description': '是否尝试改善网格质量；失败时保留原始结果并报告实际结果'}, 'reuse_manifest': {'type': 'string', 'description': '仅使用 edit_cad_feature_graph 返回的旧 mesh manifest；只有 result 及其依赖未变化时才允许复用'}, 'incremental_recompute': {'type': 'boolean', 'description': '明确允许对未影响 result 的编辑执行增量网格复用'}}, ['model'])),
    ('load_cad_feature_graph', '已退役的旧几何入口；现有资产兼容代码保留。', schema({'filename': {'type': 'string', 'description': 'models/ 下的 .feature.json 文件名'}}, ['filename'])),
    ('edit_cad_feature_graph', '已退役的旧几何入口；现有资产兼容代码保留。', schema({'filename': {'type': 'string', 'description': 'models/ 下的 .feature.json 文件名'}, 'operations': {'type': 'array', 'minItems': 1, 'items': {'type': 'object', 'properties': {'action': {'type': 'string', 'enum': ['replace_parameters', 'replace_feature', 'add_feature', 'remove_feature']}, 'feature_id': {'type': 'string'}, 'parameters': {'type': 'object'}, 'feature': {'type': 'object'}}, 'required': ['action'], 'additionalProperties': False}}}, ['filename', 'operations'])),
    ('select_cad_topology', '已退役的旧几何入口；现有资产兼容代码保留。', schema({'filename': {'type': 'string', 'description': 'models/ 下的 .mesh.json 或 .feature.json 文件名'}, 'feature_id': {'type': 'string'}, 'topology_key': {'type': 'string'}, 'dimension': {'type': 'integer', 'enum': [0, 1, 2, 3]}, 'geometry_type': {'type': 'string', 'description': '真实解析的几何族，例如 plane、cylinder、sphere、cone、torus、line、circle、point'}, 'normal': {'type': 'array', 'minItems': 3, 'maxItems': 3, 'items': {'type': 'number'}, 'description': '期望的有向单位法向，例如 [0,0,1]'}, 'normal_tolerance': {'type': 'number', 'minimum': 0, 'maximum': 1, 'default': 0.02}, 'adjacent_geometry_type': {'type': 'string', 'description': '实体边界相邻的几何族，例如选择与 cylinder 面相邻的 edge'}, 'adjacent_relation': {'type': 'string', 'enum': ['upward', 'downward'], 'description': '相邻拓扑方向：upward 为更高维边界，downward 为更低维边界'}, 'boundary_role': {'type': 'string', 'enum': ['outer', 'inner', 'mixed', 'boundary', 'unknown', 'solid'], 'description': '边界角色：outer 外边界、inner 孔/腔体边界、mixed 混合边界、boundary 任意边界'}, 'axis': {'type': 'integer', 'enum': [0, 1, 2]}, 'side': {'type': 'string', 'enum': ['min', 'max']}, 'value': {'type': 'number'}, 'tolerance': {'type': 'number', 'exclusiveMinimum': 0}, 'bbox': {'type': 'array', 'minItems': 6, 'maxItems': 6, 'items': {'type': 'number'}}, 'expected_revision': {'type': 'string'}}, ['filename'])),
    ('set_result_view', '更新后处理结果视图的字段、帧、相态、色标范围与图层显隐。', schema({'manifest_revision': {'type': 'string'}, 'layers': {'type': 'array', 'items': schema({'dataset_id': {'type': 'string'}, 'visible': {'type': 'boolean'}, 'coloring': {'type': 'string', 'enum': ['scalar', 'solid']}, 'field_id': {'type': 'string'}, 'component': {'oneOf': [{'type': 'string'}, {'type': 'integer', 'minimum': 0}]}, 'color_range': {'oneOf': [{'type': 'string', 'enum': ['auto']}, {'type': 'object', 'properties': {'min': {'type': 'number'}, 'max': {'type': 'number'}}, 'required': ['min', 'max'], 'additionalProperties': False}]}}, ['dataset_id'])}, 'field': {'type': 'string'}, 'frame': {'oneOf': [{'type': 'integer', 'minimum': 0}, {'type': 'string', 'enum': ['first', 'last']}]}, 'phase': {'type': 'string'}, 'dataset_id': {'type': 'string'}, 'source_format': {'type': 'string', 'enum': ['auto', 'mpm.native.npz', 'mpm.native.vtu']}, 'component': {'oneOf': [{'type': 'string', 'enum': ['magnitude']}, {'type': 'integer', 'minimum': 0}]}, 'color_range': {'oneOf': [{'type': 'string', 'enum': ['auto']}, {'type': 'object', 'properties': {'min': {'type': 'number'}, 'max': {'type': 'number'}}, 'required': ['min', 'max'], 'additionalProperties': False}]}})),
    ('capture_view', '截取当前已加载的真实模型（model）或结果（result）视口图像。', schema({'kind': {'type': 'string', 'enum': ['model', 'result']}, 'purpose': {'type': 'string', 'maxLength': 240}}, ['kind'])),
    ('export_result_video', '导出当前结果视口动画（webm/mp4/gif）至 reports/（终态 exported 为成功）。', schema({'format': {'type': 'string', 'enum': ['webm', 'mp4', 'gif']}, 'speed': {'type': 'number', 'minimum': 0.1, 'maximum': 10}, 'resolution': {'type': 'string', 'enum': ['source', '1080', '720', '480'], 'default': 'source'}, 'filename': {'type': 'string', 'maxLength': 100}, 'wait_seconds': {'type': 'number', 'minimum': 0, 'maximum': 30, 'default': 30}}, ['format', 'speed'])),
    ('get_result_export', '查询 request_id 视频导出进度与终态（wait_seconds<=30）。', schema({'request_id': {'type': 'string', 'pattern': '^[A-Za-z0-9_-]{1,128}$'}, 'wait_seconds': {'type': 'number', 'minimum': 0, 'maximum': 30, 'default': 0}}, ['request_id'])),
    ('cancel_result_export', '取消指定 request_id 视频导出。', schema({'request_id': {'type': 'string', 'pattern': '^[A-Za-z0-9_-]{1,128}$'}}, ['request_id'])),
    ('plot_result_curve', '从 results/ 数据文件生成曲线图至 reports/。', schema({'source': {'type': 'string'}, 'x': {'type': 'string'}, 'y': {'oneOf': [{'type': 'string'}, {'type': 'array', 'items': {'type': 'string'}, 'maxItems': 8}]}, 'series_labels': {'type': 'object', 'additionalProperties': {'type': 'string'}}, 'filename': {'type': 'string'}, 'title': {'type': 'string', 'maxLength': 160}, 'x_label': {'type': 'string', 'maxLength': 80}, 'y_label': {'type': 'string', 'maxLength': 80}, 'locale': {'type': 'string'}}, ['source'])),
    ('transform_geometry', '用4×4仿射matrix变换当前几何，保留原形状和拓扑关系。模型更新使原选区高亮与引用失效。', schema({'matrix': {'type': 'array', 'minItems': 4, 'maxItems': 4, 'items': {'type': 'array', 'minItems': 4, 'maxItems': 4, 'items': {'type': 'number'}}}}, ['matrix'])),
    ('get_workflow', '读取当前工程模式、真实用户原话及稳定消息ID、意图判断、已有确认、模型引用及显示revision。当前意图可直接引用最新用户原话，不必先查询内部ID；历史依据才使用返回的稳定message_id，不使用或猜测数据库行号。提交前结合完整上下文解释用户要的是准备、初步试算还是直接结果，不能用模式名称或单个关键词代替意图。', schema({})),
    ('find_project_conversations', '按标题查找同项目历史对话与已发布模型摘要。', schema({
        'query': {'type': 'string', 'maxLength': 200},
        'limit': {'type': 'integer', 'minimum': 1, 'maximum': 20, 'default': 8},
    })),
    ('interpret_user_request', '结合上下文记录用户意图。当前依据通常只填写逐字quote，省略message_id，由后端绑定本会话最新真实用户消息；不要估算或复用旧ID。引用历史原话时才使用get_workflow返回的稳定message_id，并同时引用最新原话；助手、工具和其他会话不能授权。scope=run仅用于用户明确要直接完成计算并交付结果，或让当前方案开始运行；提及模拟/分析不等于运行授权。prepare=准备后等确认，hold=明确暂不运行，unclear=意图不清。purpose区分初步试算与工程判断。说明理由，不要求固定口令；不明确时先完成可做的准备，在提交前集中确认。允许合理假设的初步结果不反复追问非关键细节。', schema({
        'scope': {'type': 'string', 'enum': ['prepare', 'run', 'hold', 'unclear']},
        'purpose': {'type': 'string', 'enum': ['preliminary', 'engineering', 'unspecified']},
        'rationale': {'type': 'string', 'minLength': 1, 'maxLength': 800},
        'evidence': {'type': 'array', 'minItems': 1, 'maxItems': 4, 'items': schema({
            'message_id': {'type': 'string', 'description': '通常省略。仅引用历史用户原话时填写get_workflow返回的稳定ID；显式填写的错误ID会被拒绝，不能估算或复用旧行号。'},
            'quote': {'type': 'string', 'minLength': 1, 'description': '逐字引用真实用户原话。省略message_id时只匹配当前会话最新用户消息，不能用旧要求替代最新要求。'},
        }, ['quote'])},
    }, ['scope', 'rationale', 'evidence'])),
    ('run_project_script', '已退役的旧几何入口；现有资产兼容代码保留。', schema({'source': {'type': 'string'}, 'filename': {'type': 'string'}}, ['source'])),
    ('request_decision', '就真实的关键分歧向用户提问，可在任意阶段调用。半自动重点询问足以改变结论、且没有可信依据或已获授权假设的材料参数、工况与接触选择；不要机械确认每个环节。将相关疑问合并，给推荐值、依据、影响及按假设先做初步结果的选项。已回答且条件未变的问题不重复问。stage=review适用于关键参数讨论；physics仅用于确认提交。topic标识同一问题，值稳定而不随表述改变。', schema({
        'stage': {'type': 'string', 'enum': ['geometry', 'particles', 'discretization', 'physics', 'review']},
        'topic': {'type': 'string', 'maxLength': 120},
        'title': {'type': 'string', 'maxLength': 60}, 'description': {'type': 'string', 'maxLength': 300}, 'force': {'type': 'boolean'},
        'options': {'type': 'array', 'minItems': 2, 'maxItems': 3, 'items': schema({'label': {'type': 'string'}, 'description': {'type': 'string'}, 'action': {'type': 'string', 'enum': ['continue', 'revise']}}, ['label', 'description', 'action'])},
    }, ['stage', 'title', 'description', 'options'])),
    ('create_region', '在当前模型创建区域并高亮。definition支持all、face_set、box、sphere、axis_range、polygon_prism、union/intersection/difference及surface_layer。坐标为模型单位；surface_layer的thickness为正厚度。返回区域定义、尺寸和版本。', schema({'label': {'type': 'string'}, 'definition': {'type': 'object'}}, ['label', 'definition'])),
    ('get_region', '读取当前对话选区定义、尺寸与版本；region_id=current为当前引用或创建的选区。', schema({'region_id': {'type': 'string'}}, ['region_id'])),
    ('show_region', '控制当前模型的区域高亮。region_id=current为最近创建或引用的区域；clear=true清除高亮。', schema({'region_id': {'type': 'string'}, 'clear': {'type': 'boolean'}})),
    ('prepare_particles', '生成并显示当前几何内部粒子。导入几何的spacing使用模型单位，units为m/cm/mm；region_id可选，省略为整个实体。YAML盒状模型省略spacing时使用初始化粒子。密度是否需要确认取决于实际问题的重要性，不按模式固定提问。', schema({'spacing': {'type': 'number', 'exclusiveMinimum': 0}, 'units': {'type': 'string', 'enum': ['m', 'cm', 'mm']}, 'region_id': {'type': 'string'}})),
    ('set_surface_boundary', '给当前固体粒子选区施加条件。fixed的axes为[0,1,2]子集；pressure的value为Pa且正值向内；total_force的vector为N。tolerance为米，默认按粒距确定。selection=volume支持体积区域固定。修改使原输入校验失效。', schema({'region_id': {'type': 'string'}, 'kind': {'type': 'string', 'enum': ['fixed', 'pressure', 'total_force']}, 'selection': {'type': 'string', 'enum': ['surface', 'volume']}, 'axes': {'type': 'array', 'items': {'type': 'integer'}}, 'value': {'type': 'number'}, 'vector': {'type': 'array', 'items': {'type': 'number'}}, 'tolerance': {'type': 'number'}}, ['region_id', 'kind'])),
]

# Keep the repair hand-off machine-readable for the Agent.  The long tool
# description above is intentionally stable for compatibility; append the
# invariant here so future report consumers do not have to infer it from
# free-form suggested_actions.
for _tool_index, (_tool_name, _tool_description, _tool_schema) in enumerate(EXTRA_TOOLS):
    if _tool_name == 'create_cad_feature_graph':
        EXTRA_TOOLS[_tool_index] = (
            _tool_name,
            _tool_description + ' 导入质量报告中的 repair.topology_reconfirmation_required=true 时，必须用当前 feature_revision 重新调用 select_cad_topology，并重新确认材料区、接触区和拓扑引用；只有为 false 时才能继续复用这些引用。报告还会提供 geometry_metrics（实体数量、实体总体积、包围盒尺寸和零尺寸轴）用于单位与退化几何检查。Abaqus 体网格要求 result 含三维实体体；曲面/线框结果会明确要求使用壳/梁流程或 thicken/shell，不会生成空网格。单位冲突错误还会附带结构化诊断，包含 source_units、target_units、provided_scale、expected_scale 和可执行修正。',
            _tool_schema,
        )
        break


for _name, _description, _contract in EXTRA_TOOLS:
    if _name in ('capture_view', 'plot_result_curve'):
        _contract['properties']['presentation'] = dict(type='string', enum=['diagnostic', 'deliverable'])
    if _name == 'capture_view':
        _contract['properties']['filename'] = dict(type='string')


def unified_discovery(tools):
    """Filter legacy handlers at discovery without affecting other solver adapters."""
    import os
    from . import precision_cad

    if not precision_cad.independent():
        return tools
    solver = os.getenv("PARTICRAFT_LOCAL_SOLVER")
    if os.getenv("PARTICRAFT_UNIFIED_SOLVER") != "1":
        if not solver:
            try:
                solver = integration_tools._pinned_solver()["id"]
            except (ValueError, OSError):
                return tools
        if solver != integration_tools.UNIFIED_SOLVER_ID:
            return tools
    hidden = NATIVE_GEOMETRY_TOOL_NAMES | native_import.NAMES | {
        "import_native_geometry", "import_geometry", "create_model", "run_simulation",
        "read_model_receipt", "create_fem_model", "create_abaqus_input", "edit_abaqus_input",
        "check_abaqus_input", "inspect_abaqus_input", "inspect_cad_semantics", "run_geometry_simulation",
        "submit_job", "get_results", "get_job_status", "cancel_job", "download_result",
    }
    return [item for item in tools if item[0] not in hidden]
