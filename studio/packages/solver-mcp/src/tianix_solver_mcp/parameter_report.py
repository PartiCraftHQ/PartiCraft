"""Human-readable delivery, derived only from the submitted input and API records."""
import json

LABELS = {
 'case':'模型', 'name':'名称', 'grid':'计算域与网格', 'origin':'原点', 'Lx':'X 方向长度（m）', 'Ly':'Y 方向长度（m）', 'Lz':'Z 方向长度（m）',
 'nx':'X 方向网格数', 'ny':'Y 方向网格数', 'nz':'Z 方向网格数', 'ghost_layers':'外延网格层数',
 'particles':'固体', 'water':'流体', 'enabled':'启用', 'box':'初始区域（m）', 'npp_cell':'每单元粒子数',
 'density':'密度（kg/m³）', 'initial_velocity':'初始速度（m/s）', 'velocity':'速度（m/s）', 'outlet_planes':'开放边界',
 'material':'固体材料', 'model':'本构模型', 'E':'弹性模量（Pa）', 'nu':'泊松比', 'porosity':'孔隙率',
 'mc_phi_deg':'内摩擦角（°）', 'mc_cohesion':'黏聚力（Pa）', 'mc_psi_deg':'剪胀角（°）', 'mc_tensile_strength':'抗拉强度（Pa）',
 'viscosity':'动力黏度（Pa·s）', 'dynamic_viscosity':'动力黏度（Pa·s）', 'kinematic_viscosity':'运动黏度（m²/s）',
 'bulk_modulus':'体积模量（Pa）', 'pressure':'压力解算', 'tolerance':'相对容差', 'absolute_tolerance':'绝对容差',
 'max_iterations':'最大迭代次数', 'solver':'时间与数值设置', 'backend':'计算设备', 'dt':'时间步长（s）',
 'total_time':'物理时长（s）', 'output_stride':'每隔时间步输出', 'cfl':'稳定性系数', 'pic_flip_blend':'速度传递混合系数',
 'boundary':'边界', 'fixed_planes':'计算域约束', 'plane':'平面', 'components':'约束分量', 'axes':'约束方向',
 'loads':'载荷', 'body_acceleration':'体加速度（m/s²）', 'output':'结果输出', 'dir':'保存目录',
 'write_npz':'保存粒子数据', 'write_vtu':'保存通用三维结果', 'field_variables':'输出物理量', 'csv_history':'保存时间历程',
 'contact_pressure_history':'保存接触压力历程', 'contact_history_plot':'绘制接触历程', 'pvd':'保存帧索引',
 'history_mode':'历程输出方式', 'history_stride':'历程采样间隔', 'engineering_render_mode':'图像输出方式',
 'coupled_frame_mode':'耦合结果输出方式', 'diagnostics':'诊断', 'reference':'参考解', 'verbose':'详细计算记录',
 'spacing':'粒子间距（模型单位）', 'count':'真实粒子数量', 'units':'几何坐标单位', 'boundary_conditions':'选区条件',
 'kind':'条件类型', 'selection':'作用范围', 'value':'压力（Pa）', 'vector':'总力（N）', 'total_force':'总力（N）',
 'area':'表面面积（m²）', 'particle_count':'影响粒子数量', 'tolerance_m':'映射距离容差（m）', 'region_label':'作用区域',
 'particle_input':'真实几何粒子输入', 'thickness':'表层厚度（模型单位）', 'definition':'区域定义', 'type':'类型',
 'polygon':'多边形顶点', 'range':'坐标范围', 'axis':'坐标轴', 'surface':'表面范围', 'regions':'组合区域',
 'schema_version':'输入格式版本', 'mpm':'物质点设置', 'initial':'初始物质点', 'bounds_m':'区域边界（m）',
 'cells':'XYZ 网格数', 'lengths_m':'XYZ 计算域尺寸（m）', 'density_kg_m3':'密度（kg/m³）', 'E_pa':'弹性模量（Pa）',
 'mc':'莫尔－库仑参数', 'phi_deg':'内摩擦角（°）', 'psi_deg':'剪胀角（°）', 'cohesion':'黏聚力（Pa）',
 'softening_mode':'软化模式', 'tension_mode':'拉伸处理', 'walls':'约束面', 'gravity_m_s2':'XYZ 重力加速度（m/s²）',
 'gravity_ramp_time':'重力加载过渡时间（s）', 'time':'时间设置', 'end_s':'计算时长（s）',
 'initial_dt_s':'初始时间步（s）', 'min_dt_s':'最小时间步（s）', 'max_dt_s':'最大时间步（s）',
 'frame_count':'输出帧数', 'solid_field_variables':'固体输出量',
 'min':'最小坐标（m）', 'max':'最大坐标（m）', 'center':'中心坐标（m）', 'radius':'半径（m）',
 'origin_m':'计算域原点（m）', 'axes_m':'正交网格节点轴坐标（m）', 'max_level':'八叉树最大加密层级',
 'refinement':'网格局部加密区', 'particle_refinement':'物质点加密区', 'adapt':'自适应网格配置',
 'cut_cell_seeding':'自由面切网格布点', 'octree':'八叉树网格参数', 'fluid':'流体相设置',
 'rigids':'刚体部件列表', 'coupling':'流固耦合设置', 'stages':'分阶段分析步',
 'impermeable':'不透水固体浸没耦合', 'grain_diameter_m':'有效颗粒粒径（m）', 'drag_model':'渗流曳力模型',
 'porosity_coupling':'孔隙度耦合', 'two_way':'双向流固耦合',
 'inlets':'流体射流/入口边界', 'outlets':'流体出口边界', 'fluxes':'多孔渗流通量边界',
 'faces':'边界面条件', 'planes':'任意倾斜接触平面', 'tractions':'表面牵引力边界（Pa）',
 'seepage_faces':'渗流溢出面边界', 'wave_zones':'造波/消波海绵层', 'viscous_absorbing':'黏性人工吸收边界',
 'center_m':'中心坐标（m）', 'center_xy_m':'水平中心坐标（m）', 'center_a_m':'轴线起点（m）', 'center_b_m':'轴线终点（m）',
 'base_m':'底面中心坐标（m）', 'radius_m':'半径（m）', 'height_m':'高度（m）', 'length_m':'长度（m）',
 'z_range_m':'Z 向范围（m）', 'y_range_m':'Y 向范围（m）', 'x_range_m':'X 向范围（m）',
 'velocity_m_s':'速度向量（m/s）', 'flow_rate_m3_s':'体积流量（m³/s）', 'flux_m_s':'渗流通量（m/s）',
 'traction_pa':'表面牵引力（Pa）', 'pressure_pa':'压力（Pa）', 'cohesion_pa':'黏聚力（Pa）', 'tensile_strength_pa':'抗拉强度（Pa）',
 'yield_stress_pa':'屈服应力（Pa）', 'bulk_modulus_pa':'体积模量（Pa）', 'viscosity_pa_s':'动力黏度（Pa·s）',
 'gravity_ramp_s':'重力斜坡加载时长（s）', 'exclusions':'几何挖除区域', 'additional_bounds_m':'附加长方体区域（m）',
 'motion':'刚体运动/自由度', 'mass_kg':'刚体质量（kg）', 'angular_velocity_rad_s':'角速度（rad/s）',
 'initial_pose':'初始位姿', 'translation_m':'平移向量（m）', 'quaternion_wxyz':'旋转四元数 [w,x,y,z]',
 'mesh':'刚体表面网格', 'mesh_scale':'网格缩放系数', 'geostatic':'初始地应力平衡',
 'dynamic_viscosity_pa_s':'动力黏度（Pa·s）', 'cavitation_pressure_pa':'空化压力下界（Pa）',
 'permeability_m2':'本征渗透率（m²）', 'forchheimer_per_m':'Forchheimer 惯性阻力系数（1/m）',
 'friction_coefficient':'摩擦系数', 'restitution':'恢复系数', 'udf':'用户自定义插件（UDF）',
 'shape':'几何形状', 'normal':'法向向量', 'span_m':'截面跨度（m）', 'polygon_2d_m':'二维多边形窗口（m）',
 'outlet_mode':'出口模式', 'mode':'模式', 'unidirectional':'单向防倒灌', 'allow_backflow':'允许回流倒灌',
 'active_time_s':'激活时间窗（s）', 'profile':'速度剖面', 'keyframes':'时变关键帧',
 'vertices_xy_m':'XY 多边形顶点（m）', 'vertices_xz_m':'XZ 多边形顶点（m）', 'vertices_yz_m':'YZ 多边形顶点（m）',
 'contact':'接触设置', 'formulation':'接触格式', 'friction_mu':'摩擦系数', 'rigid_substeps':'刚体子步数',
 'seeding':'粒子布点', 'snapshot_format':'快照格式',
 'contact_zones':'刚体接触加密区', 'rigid_surfaces':'刚体表面加密区', 'rigid_surface':'刚体表面加密',
 'rigid_tip':'刚体尖端加密', 'liquid_surface':'液面自由面加密', 'elevation_band':'高程切片加密带',
 'slab':'切片加密带', 'keep_fixed_regions':'保留静态加密区', 'split_max_generations':'质点分裂最大代数',
 'near_media_only':'仅限介质邻近区', 'media_clearance_m':'介质邻近净空（m）',
 'active_bounds_m':'生效空间窗口（m）', 'exclude_fixed_boxes':'排除固定盒刚体',
 'point_frame':'参考点坐标系', 'wall_level':'壁面加密层级', 'wall_planes':'加密壁面列表',
 'speed_level':'高速区加密层级', 'speed_bounds_m':'高速区空间窗口（m）',
 'solid_particles':'固相粒子加密准则', 'min_plastic_strain':'最小塑性应变阈值',
 'min_speed_m_s':'最小触发速度（m/s）', 'release_speed_m_s':'粗化释放速度（m/s）',
 'xy_bounds_m':'水平窗口 [xmin,ymin,xmax,ymax]（m）', 'distance_m':'加密带宽距离（m）',
 'bands':'分级加密带宽', 'bands_m':'分级加密距离列表（m）',
}
VALUES = {'solid':'固体', 'uniform':'均匀网格', 'box':'长方体', 'apex':'锥顶截断',
 'x_min':'X 最小端', 'x_max':'X 最大端', 'y_min':'Y 最小端', 'y_max':'Y 最大端',
 'z_min':'底面', 'z_max':'顶面', 'x_sides':'X 向两侧', 'y_sides':'Y 向两侧',
 'displacement':'位移', 'velocity':'速度', 'stress':'应力', 'strain':'应变',
 'linear_elastic':'线弹性', 'drucker_prager':'德鲁克－普拉格', 'mohr_coulomb':'莫尔－库仑',
 'gpu':'GPU', 'none':'关闭', 'full':'完整', 'fixed':'固定', 'pressure':'压力', 'total_force':'总力',
 'volume':'体积区域', 'surface':'表面', 'xmin':'X 最小端', 'xmax':'X 最大端', 'ymin':'Y 最小端', 'ymax':'Y 最大端', 'zmin':'底面', 'zmax':'顶面',
 'velocity_magnitude':'速度大小', 'displacement_magnitude':'位移大小', 'water_pressure':'水压力', 'von_mises':'等效应力',
 'face_set':'所选表面', 'surface_layer':'表层体积', 'polygon_prism':'多边形柱体', 'intersection':'交集', 'difference':'差集', 'union':'并集', 'all':'完整实体', 'axis_range':'坐标范围',
 'octree':'显式加密八叉树网格', 'orthogonal':'非均匀正交网格', 'rectilinear':'非均匀正交网格',
 'explicit':'显式准则自适应', 'legacy':'显式准则自适应（兼容）', 'world_initial':'初始世界坐标系', 'body_local':'刚体局部坐标系',
 'coupled':'单体隐式流固耦合', 'cylinder':'圆柱体', 'sphere':'球体', 'capsule':'胶囊体',
 'disk':'圆盘截面', 'rect':'矩形截面', 'parabolic':'抛物线剖面', 'double_parabolic':'双向抛物线剖面',
 'pressure_zero':'零表压自由出口', 'pressure_specified':'指定背压出口', 'flow_rate':'定量流量控制', 'dfg_traction':'自然牵引出口',
 'distribution':'外部离散粒子资产', 'inlet':'速度/射流入口', 'outlet':'自由/压力出口', 'wall':'固壁边界', 'slip':'滑移边界',
 'frictional':'摩擦接触边界', 'kinematic':'运动学驱动', 'dynamic':'六自由度动力学', 'ergun':'Ergun 渗流曳力'}

_VOLUME_SHAPES = frozenset({'box', 'cylinder', 'sphere', 'polygon_prism'})
_PLANE_KEYS = frozenset({'x_min', 'x_max', 'y_min', 'y_max', 'z_min', 'z_max', 'xmin', 'xmax', 'ymin', 'ymax', 'zmin', 'zmax'})


def text(value):
    if value is True: return '是'
    if value is False: return '否'
    if value is None: return '未指定'
    if isinstance(value, str): return VALUES.get(value, value)
    if isinstance(value, (list, tuple)): return '；'.join(text(item) for item in value)
    return str(value)


def _port_item_tag(index, item):
    if not isinstance(item, dict):
        return str(index + 1)
    raw_plane = item.get('plane')
    plane_str = raw_plane.strip().lower() if isinstance(raw_plane, str) else ''
    has_plane = plane_str in _PLANE_KEYS
    raw_shape = item.get('shape')
    shape_str = raw_shape.strip().lower() if isinstance(raw_shape, str) and raw_shape.strip() else None
    if shape_str is None and not has_plane:
        if 'bounds_m' in item:
            shape_str = 'rect' if item.get('normal') is not None else 'box'
        elif 'center_a_m' in item or 'center_xy_m' in item or ('center_m' in item and ('length_m' in item or 'height_m' in item) and 'radius_m' in item):
            shape_str = 'cylinder'
        elif any(k in item for k in ('vertices_xy_m', 'vertices_xz_m', 'vertices_yz_m')):
            shape_str = 'polygon_prism'
        elif 'center_m' in item and 'span_m' in item:
            shape_str = 'rect'
        elif 'center_m' in item and 'radius_m' in item:
            shape_str = 'disk' if item.get('normal') is not None else 'sphere'

    if has_plane and shape_str not in _VOLUME_SHAPES:
        plane_cn = VALUES.get(plane_str, raw_plane)
        is_window = (
            'bounds_m' in item
            or ('center_m' in item and 'radius_m' in item)
            or 'polygon_2d_m' in item
        )
        if is_window:
            return f'{index + 1}（外表面局部窗口 · {plane_cn}，同面其余保持封闭壁）'
        return f'{index + 1}（外表面整面开放 · {plane_cn}）'

    shape_cn = VALUES.get(shape_str, shape_str or '任意区域')
    if shape_str in ('disk', 'rect'):
        return f'{index + 1}（域内任意截面 · {shape_cn}）'
    return f'{index + 1}（域内任意体源汇 · {shape_cn}）'


def parameter_report(parameters, assumptions, particle_input=None):
    rows = []
    is_coupled_biot = (
        isinstance(parameters, dict)
        and isinstance(parameters.get('mpm'), dict)
        and (isinstance(parameters.get('fluid'), dict) or isinstance(parameters.get('coupling'), dict))
    )
    def visit(value, prefix=(), parent_key=None):
        if isinstance(value, dict):
            for key, item in value.items():
                if key.endswith('_id') or key in ('source_npz', 'file_id', 'owner_id', 'face_ids'): continue
                label = LABELS.get(key, key.replace('_', ' '))
                if key == 'density_kg_m3' and is_coupled_biot and prefix and prefix[0] == LABELS['mpm']:
                    label = '干骨架表观密度 ρ_d=(1-n₀)ρ_s（kg/m³）'
                if not prefix and key == 'material' and parameters.get('particles', {}).get('enabled') is False:
                    label += '（固体关闭，不参与本次求解）'
                visit(item, (*prefix, label), key)
        elif isinstance(value, list) and any(isinstance(item, dict) for item in value):
            is_port_list = parent_key in ('inlets', 'outlets')
            for i, item in enumerate(value):
                item_label = _port_item_tag(i, item) if is_port_list else str(i + 1)
                visit(item, (*prefix, item_label), None)
        else:
            rows.append({'parameter': ' / '.join(prefix), 'value': text(value)})
    visit(parameters)
    if particle_input: visit(particle_input, (LABELS['particle_input'],))
    escape = lambda value: str(value).replace('|', '\\|').replace('\n', ' ')
    table = '| 参数 | 本次采用值 |\n|---|---|\n' + '\n'.join('| '+escape(row['parameter'])+' | '+escape(row['value'])+' |' for row in rows)
    notes = list(assumptions or [])
    document = '# 本次模型参数\n\n'+table+'\n\n## 假设与说明\n\n'+('\n'.join('- '+str(note) for note in notes) or '未另行声明假设；表内为本次提交的全部配置值。')+'\n'
    return dict(rows=rows, table=table, assumptions=notes, document=document)
