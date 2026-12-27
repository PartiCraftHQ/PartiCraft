"""Agent tools for the independent, version-pinned public solver protocol.

No numerical implementation is imported here. Parameters are passed intact to
the solver's published profile; persisted references belong to this conversation.
"""
from __future__ import annotations

import ast
import copy
import hashlib
import json
import math
import os
from pathlib import Path, PureWindowsPath
import re
import time
from contextlib import contextmanager, ExitStack
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from uuid import uuid4
from datetime import datetime, timezone

from .input_yaml import load_native_yaml
from .prepared_input import output_tool_schema
from particraft_preprocessing import preview_cache
from .cad_diagnostics import summarize as summarize_cad

from tianix_solver_sdk.error_sanitize import (
    has_internal_leak,
    sanitize_public_error_payload,
    sanitize_public_error_text,
)
from tianix_solver_sdk.integration import SolverIntegrationClient, SolverIntegrationError
from tianix_solver_sdk.distribution import ReferenceClient, preprocessing_only, unavailable
from tianix_solver_sdk.workspace import atomic_bytes, atomic_json, contained, path_lock, read_json_resilient

from . import engineering
from .legacy_case_migration import initial_geometry_filter, is_legacy_pre_v1_case, migrate_legacy_case
from .precision_cad import OCTREE_REFINEMENT, particles_per_axis_schema


def schema(properties, required=()):
    return dict(type='object', properties=properties, required=list(required), additionalProperties=False)


_UNIFIED_PARAMETERS_SCHEMA = {
    'type': 'object',
    'additionalProperties': True,
    'properties': {
        'schema_version': {'type': 'string'},
        'name': {'type': 'string'},
        'grid': {'type': 'object', 'additionalProperties': True, 'description': 'kind, origin_m, lengths_m, cells, axes_m, refinement, adapt'},
        'mpm': {'type': 'object', 'additionalProperties': True, 'description': 'material, initial, regions, split'},
        'fluid': {'type': 'object', 'additionalProperties': True, 'description': 'initial, regions, density_kg_m3'},
        'coupling': {'type': 'object', 'additionalProperties': True, 'description': 'porosity, impermeable'},
        'rigids': {'type': 'array', 'items': {'type': 'object'}},
        'boundary': {'type': 'object', 'additionalProperties': True, 'description': 'walls, inlets, outlets, planes'},
        'loads': {'type': 'object', 'additionalProperties': True, 'description': 'gravity_m_s2, geostatic'},
        'stages': {'type': 'array', 'items': {'type': 'object'}},
        'time': {'type': 'object', 'additionalProperties': True, 'description': 'dt_s, end_s'},
        'output': output_tool_schema(),
        'advanced': {'type': 'object'},
        'extensions': {'type': 'object'},
    },
}

_PARTICLES_PER_AXIS_SCHEMA = particles_per_axis_schema(maximum=8)

_COMPOSE_PART_SCHEMA = schema({
    'name': {'type': 'string'},
    'id': {'type': 'string'},
    'feature_ids': {'type': 'array', 'minItems': 1, 'items': {'type': 'string'}},
    'role': {'type': 'string', 'enum': ['rigid', 'deformable', 'fluid', 'solid', 'water']},
    'role_tag': {'type': 'string'},
    'material': {'type': 'object', 'additionalProperties': True, 'description': 'kind, density_kg_m3'},
    'motion': {'type': 'object', 'additionalProperties': True, 'description': 'kind, free_translation_axes, free_rotation_axes'},
    'initial_pose': {'type': 'object', 'additionalProperties': True},
    'friction_coefficient': {'type': 'number', 'minimum': 0},
    'initial_velocity_m_s': {'type': 'array', 'minItems': 3, 'maxItems': 3, 'items': {'type': 'number'}},
    'velocity_m_s': {'type': 'array', 'minItems': 3, 'maxItems': 3, 'items': {'type': 'number'}},
    'spacing_mm': {'type': 'number', 'exclusiveMinimum': 0},
    'particles_per_axis': dict(_PARTICLES_PER_AXIS_SCHEMA),
    'deflection_mm': {'type': 'number', 'exclusiveMinimum': 0},
    'allow_analytic': {'type': 'boolean'},
    'fixed': {'type': 'boolean', 'default': False},
}, ['role'])
_COMPOSE_PART_SCHEMA['anyOf'] = [
    {'required': [key], 'properties': {key: {'type': 'string', 'pattern': r'\S'}}}
    for key in ('name', 'id')
]
_COMPOSE_PART_SCHEMA['x-model-required'] = _COMPOSE_PART_SCHEMA['anyOf'][0]['properties']

TOOLS = [
    ('get_solver_profile', '按当前 descriptor 读取求解器 Schema 切片(section/pointer/parameter_path)、模板或结果格式。', schema({
        'kind': {'type': 'string', 'enum': ['schema', 'catalog', 'native_schema', 'native_catalog', 'capabilities', 'operations', 'result_formats'], 'default': 'schema'},
        'pointer': {'type': 'string'},
        'section': {'type': 'string'},
        'parameter_path': {'type': 'string'},
        'full': {'type': 'boolean', 'default': False},
    })),
    ('register_solver_asset', '登记求解资产，返回 artifact_id、摘要与 role。', schema({
        'path': {'type': 'string'}, 'role': {'type': 'string'}, 'media_type': {'type': 'string', 'default': 'application/octet-stream'},
    }, ['path', 'role'])),
    ('compose_solver_case', '精确CAD刚体/固液去重叠、导出登记、组装SI UnifiedCase并校验返回validation_id。', schema({
        'operation_id': {'type': 'string', 'minLength': 1, 'description': '预存键，重试复用，新组装换键。'},
        'document_id': {'type': 'string'},
        'expected_revision': {'type': 'integer', 'minimum': 1},
        'title': {'type': 'string'},
        'name': {'type': 'string'},
        'parts': {'type': 'array', 'minItems': 1, 'items': _COMPOSE_PART_SCHEMA},
        'spacing_mm': {'type': 'number', 'exclusiveMinimum': 0},
        'particles_per_axis': {**_PARTICLES_PER_AXIS_SCHEMA, 'default': 2},
        'grid_mode': {'type': 'string', 'enum': ['octree', 'uniform', 'orthogonal'], 'default': 'octree'},
        'octree_refinement': OCTREE_REFINEMENT,
        'contact_grading': {'type': 'object', 'description': '刚体初始包络近细远疏正交轴。近场≤spacing_mm，padding_mm覆盖扫掠。', 'additionalProperties': False, 'properties': {
            'estimate_only': {'type': 'boolean'}, 'max_growth': {'type': 'number', 'exclusiveMinimum': 1},
            'coarse_spacing_mm': {'type': 'number', 'exclusiveMinimum': 0},
            'padding_mm': {'type': 'number', 'minimum': 0},
            'candidate_budget': {'type': 'integer', 'minimum': 1, 'maximum': 5000000},
        }},
        'grid_kind': {'type': 'string', 'enum': ['octree', 'uniform', 'orthogonal']},
        'grid_override': {'type': 'object', 'additionalProperties': True, 'description': 'kind, origin_m, lengths_m, cells, refinement, adapt'},
        'grid': {'type': 'object', 'additionalProperties': True, 'description': 'kind, origin_m, lengths_m, cells, axes_m, refinement, adapt'},
        'coupling': {'type': 'object', 'additionalProperties': True, 'description': 'porosity, impermeable'},
        'boundary': {'type': 'object', 'additionalProperties': True, 'description': 'walls, inlets, outlets, planes'},
        'loads': {'type': 'object', 'additionalProperties': True, 'description': 'gravity_m_s2, geostatic'},
        'time': {'type': 'object', 'additionalProperties': True, 'description': 'dt_s, end_s'},
        'stages': {'type': 'array', 'items': {'type': 'object'}},
        'output': dict(output_tool_schema(), additionalProperties=True),
        'advanced': {'type': 'object', 'additionalProperties': True},
        'overrides': {'type': 'object', 'additionalProperties': True, 'description': 'grid, mpm, fluid, rigids, boundary, loads, time, output'},
        'assumptions': {'type': 'array', 'items': {'type': 'string', 'minLength': 1}},
        'validate': {'type': 'boolean', 'default': True},
    }, ['parts'])),
    ('import_solver_case', '一步导入既有 .json/.yaml/.yml 算例或目录，自动登记资产并校验返回 validation_id。', schema({
        'case_path': {'type': 'string', 'minLength': 1},
        'title': {'type': 'string'},
        'overrides': {'type': 'object', 'additionalProperties': True},
        'validate': {'type': 'boolean', 'default': True},
    }, ['case_path'])),
    ('validate_solver_input', '按当前descriptor校验parameters和assets，返回validation_id、issues、field_corrections。', schema({
        'parameters': _UNIFIED_PARAMETERS_SCHEMA,
        'assets': {'type': 'array', 'items': {'type': 'object'}},
        'operation_id': {'type': 'string', 'default': 'solve'},
        'required_features': {'type': 'array', 'items': {'type': 'string'}},
        'assumptions': {'type': 'array', 'items': {'type': 'string', 'minLength': 1}},
        'title': {'type': 'string'},
        'analysis_id': {'type': 'string'},
    }, ['parameters'])),
    ('submit_solver_job', '异步提交有效 validation_id（幂等）；建议配 follow_up 或 get_solver_job 等待。', schema({
        'validation_id': {'type': 'string', 'default': 'current'}, 'idempotency_key': {'type': 'string'}, 'title': {'type': 'string'},
        'allow_previous_validated': {'type': 'boolean', 'default': False, 'description': '明确选择重跑旧校验输入，不包含其后的修改。'},
        'analysis_id': {'type': 'string'},
        'follow_up': {'type': 'string', 'minLength': 1, 'maxLength': 6000},
    })),
    ('get_solver_job', '查询作业状态与事件（等待设 wait_seconds=15..30，可用 follow_up 续办）。', schema({
        'job_id': {'type': 'string', 'default': 'current'}, 'wait_seconds': {'type': 'number', 'minimum': 0, 'maximum': 30, 'default': 0},
        'follow_up': {'type': 'string', 'minLength': 1, 'maxLength': 6000},
        'cancel_follow_up': {'type': 'boolean'},
    })),
    ('cancel_solver_job', '请求取消求解作业。', schema({'job_id': {'type': 'string', 'default': 'current'}})),
    ('get_solver_results', '检索结果目录或执行 float64 定量分析（stats/probe/time_series，可 save_csv_path）。', schema({
        'job_id': {'type': 'string', 'default': 'current'},
        'manifest_path': {'type': 'string'},
        'run_result_path': {'type': 'string'},
        'manifest_revision': {'type': 'string'}, 'full': {'type': 'boolean', 'default': False},
        'query': {'type': 'string', 'enum': ['datasets', 'fields', 'samples', 'artifacts', 'display_sources', 'stats', 'probe', 'time_series']},
        'quantiles': {'type': 'array', 'minItems': 1, 'items': {'type': 'number', 'minimum': 0, 'maximum': 1},
                      'description': 'stats 额外分位点（0 到 1），按完整活跃有限样本计算。'},
        'dataset_id': {'type': 'string'}, 'phase': {'type': 'string'}, 'field_id': {'type': 'string'},
        'source_id': {'type': 'string'},
        'role': {'type': 'string'}, 'search': {'type': 'string'},
        'offset': {'type': 'integer', 'minimum': 0}, 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 200},
        'frame': {'oneOf': [{'type': 'integer', 'minimum': 0}, {'type': 'string', 'enum': ['first', 'last']}]},
        'component': {'oneOf': [{'type': 'string', 'enum': ['magnitude']}, {'type': 'integer', 'minimum': 0}]},
        'particle_ids': {'type': 'array', 'minItems': 1, 'maxItems': 32, 'items': {'type': 'integer', 'minimum': 0}},
        'point_m': {'type': 'array', 'minItems': 3, 'maxItems': 3, 'items': {'type': 'number'}},
        'radius_m': {'type': 'number', 'exclusiveMinimum': 0},
        'k_nearest': {'type': 'integer', 'minimum': 1, 'maximum': 16, 'default': 1},
        'frames': {'type': 'array', 'minItems': 1, 'maxItems': 120, 'items': {'type': 'integer', 'minimum': 0}},
        'stride': {'type': 'integer', 'minimum': 1},
        'metric': {'type': 'string', 'enum': ['max', 'min', 'mean', 'l2_norm', 'all'], 'default': 'max'},
        'save_csv_path': {'type': 'string'},
    })),
    ('inspect_project_image', '读取工作区图片供视觉检查；deliverable 在对话正式展示。', schema({
        'path': {'type': 'string'}, 'presentation': {'type': 'string', 'enum': ['diagnostic', 'deliverable']},
    }, ['path'])),
    ('read_project_python_log', '按范围、尾部或 search 读取本对话 Python 日志。', schema({
        'task_id': {'type': 'string'}, 'offset': {'type': 'integer', 'minimum': 0},
        'length': {'type': 'integer', 'minimum': 1, 'maximum': 65536},
        'tail_bytes': {'type': 'integer', 'minimum': 1, 'maximum': 65536},
        'search': {'type': 'string', 'minLength': 1}, 'snapshot_bytes': {'type': 'integer', 'minimum': 0},
    })),
    ('download_solver_artifacts', '下载结果或诊断 artifact_ids 至工作区并校验摘要。', schema({
        'job_id': {'type': 'string', 'default': 'current'},
        'manifest_revision': {'type': 'string'},
        'artifact_ids': {'type': 'array', 'minItems': 1, 'items': {'type': 'string', 'minLength': 1}},
        'output_dir': {'type': 'string'},
    }, ['artifact_ids'])),
    ('show_solver_result', '在后处理视口打开作业结果或本地 result.json。', schema({
        'job_id': {'type': 'string', 'default': 'current'}, 'dataset_id': {'type': 'string'}, 'sample_id': {'type': 'string'},
        'manifest_path': {'type': 'string'},
        'run_result_path': {'type': 'string'},
        'manifest_revision': {'type': 'string'},
        'source_format': {'type': 'string', 'enum': ['auto', 'mpm.native.vtu', 'mpm.native.npz'], 'default': 'auto'},
        'frame_index': {'type': 'integer', 'minimum': 0}, 'field_id': {'type': 'string'},
        'component': {'oneOf': [{'type': 'string', 'enum': ['magnitude']}, {'type': 'integer', 'minimum': 0}]},
        'color_range': {'oneOf': [{'type': 'string', 'enum': ['auto']}, {'type': 'object', 'properties': {'min': {'type': 'number'}, 'max': {'type': 'number'}}, 'required': ['min', 'max'], 'additionalProperties': False}]},
        'appearance_path': {'type': 'string'},
    })),
]
_PREVIEW_LAYERS_SCHEMA = schema({
    'grid': {'type': 'boolean'},
    'particles': {'type': 'boolean'},
    'solid_particles': {'type': 'boolean'},
    'fluid_particles': {'type': 'boolean'},
})

TOOLS.append(('open_solver_result', '只读打开已有作业或 result.json 后处理视图。', TOOLS[-1][2]))
TOOLS.append(('show_solver_input_preview', '在前处理显式打开算例或 validation_id 的网格、粒子与端口图层。', schema({
    'validation_id': {'type': 'string'},
    'job_id': {'type': 'string'},
    'input_path': {'type': 'string'},
    'layers': _PREVIEW_LAYERS_SCHEMA,
    'input_sha256': {'type': 'string'},
    'document_id': {'type': 'string'},
    'expected_revision': {'type': 'integer', 'minimum': 1},
})))
NAMES = frozenset(t[0] for t in TOOLS)
ALIASES = frozenset({'get_solver_capabilities', 'get_material_schema', 'create_model', 'run_simulation',
                     'submit_job', 'get_job_status', 'get_results', 'download_result', 'cancel_job',
                     'pause_solver_job', 'pause_job', 'resume_solver_job', 'resume_job'})
ALL_NAMES = NAMES | ALIASES
TERMINAL = frozenset({'succeeded', 'failed', 'cancelled', 'interrupted'})
RESULT_READ_NAMES = frozenset({'get_solver_job', 'get_job_status', 'get_solver_results', 'get_results',
                              'show_solver_result', 'open_solver_result', 'download_result', 'download_solver_artifacts'})
SOLVER_ID = 'mpm.partitioned.solid-water'
UNIFIED_SOLVER_ID = 'mpm.unified.implicit'
SUPPORTED_SOLVER_IDS = frozenset({SOLVER_ID, UNIFIED_SOLVER_ID})

ENGINEERING_GUARDRAILS = {
    'geotechnical_staged_excavation': (
        '岩土分步开挖前须先建立稳定初始地应力（启用 loads.geostatic: '
        '{"enable": true, "k0": 0.5, "rebalance_time": 0.2}，纯固相也可设置再平衡时长）。新建时省略 rebalance_mean_velocity_tolerance，按重力和最小格距采用无量纲判据。显式值含 0 均按 m/s 保留。'
        '开挖阶段设 reset_displacement: true，严禁无初始地应力突加重力塌落后再开挖。'
    ),
    'brittle_fracture_boundary': (
        '内置连续介质本构及 mpm.split（仅体积分裂）不含断裂能裂纹扩展；'
        '脆性材料需求须明确区分“起裂应力筛查”与“真实碎裂预测”，严禁伪装成碎裂预测。'
    ),
    'octree_explicit_refinement': (
        '八叉树 max_level>=1 禁自动 AMR（first_principles/universal/zz_equidistribution/auto/裸 adapt:true），须显式配 refinement 或 adapt(mode="explicit")；零层设 max_level=0。'
        '策略：① 刚体用 contact_zones(near_media_only:true+bands)；② 液面用 liquid_surface(窗口+min_speed_m_s)；③ 边坡用 refinement 或限域 solid_particles；④ 耦合组合上述+端口加密。'
    ),
    'coupled_dry_density': 'Biot 耦合 mpm.material.density_kg_m3 须为干骨架表观密度 ρ_d=(1-n₀)ρ_s，禁填颗粒真密度或饱和密度。',
    'arbitrary_fluid_ports': (
        'boundary.inlets[] 与 boundary.outlets[]（含 stages[].boundary）全网格支持纯流体与流固耦合：'
        '① 外表面指定 plane（x_min..z_max）及可选局部窗口（bounds_m / center_m+radius_m / polygon_2d_m）；'
        '② 域内省略 plane，指定 shape: "disk"|"rect"|"box"|"cylinder"|"sphere"|"polygon_prism"；'
        '③ 入口用 velocity_m_s 或 flow_rate_m3_s，出口 outlet_mode 支持 "pressure_zero"|"pressure_specified"|"flow_rate"。'
    ),
}

UNIFIED_STARTER_TEMPLATES = {
    'recommended_workflow': (
        '建模后优先调用 compose_solver_case(parts=[...], loads=..., time=...) 一步导出 CAD 资产、登记 asset:<role>、'
        '组装网格并完成 validate_solver_input。手动编写 parameters 请严格参照下方模板字段。'
    ),
    'coupled_fsi_octree': {
        'schema_version': '1.1',
        'name': 'coupled_fsi_example',
        'grid': {
            'kind': 'octree',
            'origin_m': [0.0, 0.0, 0.0],
            'lengths_m': [1.0, 0.4, 0.6],
            'cells': [10, 4, 6],
            'max_level': 2,
            'adapt': {
                'mode': 'explicit',
                'every_steps': 5,
                'contact_zones': [{'rigids': ['pile'], 'near_media_only': True, 'bands': [{'level': 2, 'distance_m': 0.08}]}],
                'liquid_surface': {'level': 2, 'min_speed_m_s': 0.15, 'bounds_m': [0.0, 0.0, 0.0, 1.0, 0.4, 0.55]},
            },
        },
        'mpm': {
            'material': {'model': 'mohr_coulomb', 'density_kg_m3': 1640.0, 'E_pa': 3.0e7, 'nu': 0.3, 'mohr_coulomb': {'phi_deg': 32.0, 'cohesion_pa': 5000.0}},
            'initial': {'kind': 'distribution', 'file': 'asset:deformable_soil_particles', 'reference_bounds_m': [0.0, 0.0, 0.0, 0.6, 0.4, 0.25]},
        },
        'fluid': {
            'material': {'density_kg_m3': 1000.0, 'dynamic_viscosity_pa_s': 1.0e-3, 'bulk_modulus_pa': 2.0e7},
            'initial': {'kind': 'distribution', 'file': 'asset:fluid_water_particles'},
        },
        'coupling': {'porosity': 0.38, 'grain_diameter_m': 0.002},
        'rigids': [{'id': 'pile', 'mesh': 'asset:rigid_pile_surface', 'motion': {'kind': 'fixed'}}],
        'loads': {'gravity_m_s2': [0.0, 0.0, -9.81]},
        'time': {'end_s': 1.0, 'initial_dt_s': 1.0e-3},
        'output': {'frame_count': 25},
    },
    'solid_geotech_geostatic': {
        'schema_version': '1.1',
        'name': 'geotech_slope_geostatic',
        'grid': {
            'kind': 'octree',
            'origin_m': [0.0, 0.0, 0.0],
            'lengths_m': [10.0, 2.0, 6.0],
            'cells': [20, 4, 12],
            'max_level': 1,
            'refinement': [{'level': 1, 'bounds_m': [0.0, 0.0, 0.0, 8.0, 2.0, 4.0]}],
        },
        'mpm': {
            'material': {
                'model': 'mohr_coulomb',
                'density_kg_m3': 1720.0,
                'E_pa': 4.0e7,
                'nu': 0.32,
                'mohr_coulomb': {'phi_deg': 30.0, 'cohesion_pa': 12000.0},
            },
            'initial': {'kind': 'box', 'bounds_m': [0.0, 0.0, 0.0, 8.0, 2.0, 4.0], 'npp_cell': [2, 2, 2]},
        },
        'fluid': {
            'material': {'density_kg_m3': 1000.0, 'dynamic_viscosity_pa_s': 1.0e-3, 'bulk_modulus_pa': 2.0e7},
            'initial': {'kind': 'box', 'bounds_m': [0.0, 0.0, 0.0, 8.0, 2.0, 1.5], 'npp_cell': [2, 2, 2]},
        },
        'coupling': {'porosity': 0.35, 'permeability_m2': 1.0e-9},
        'loads': {'gravity_m_s2': [0.0, 0.0, -9.81], 'geostatic': {'enable': True, 'k0': 0.5, 'rebalance_time': 0.2}},
        'time': {'end_s': 2.0, 'initial_dt_s': 5.0e-3},
        'output': {'frame_count': 20},
    },
    'dry_solid_geostatic': {
        'schema_version': '1.1',
        'name': 'dry_slope_geostatic',
        'grid': {
            'kind': 'octree',
            'origin_m': [0.0, 0.0, 0.0],
            'lengths_m': [10.0, 2.0, 6.0],
            'cells': [20, 4, 12],
            'max_level': 1,
            'refinement': [{'level': 1, 'bounds_m': [0.0, 0.0, 0.0, 8.0, 2.0, 4.0]}],
        },
        'mpm': {
            'material': {
                'model': 'mohr_coulomb',
                'density_kg_m3': 1900.0,
                'E_pa': 3.5e7,
                'nu': 0.30,
                'mohr_coulomb': {'phi_deg': 28.0, 'cohesion_pa': 0.0},
            },
            'initial': {'kind': 'box', 'bounds_m': [0.0, 0.0, 0.0, 8.0, 2.0, 4.0], 'npp_cell': [2, 2, 2]},
        },
        'loads': {'gravity_m_s2': [0.0, 0.0, -9.81], 'geostatic': {'enable': True, 'k0': 0.5}},
        'time': {'end_s': 2.0, 'initial_dt_s': 5.0e-3},
        'output': {'frame_count': 20},
    },
    'fluid_ports_octree': {
        'schema_version': '1.1',
        'name': 'fluid_channel_inlet_outlet',
        'grid': {
            'kind': 'octree',
            'origin_m': [0.0, 0.0, 0.0],
            'lengths_m': [2.0, 0.4, 0.6],
            'cells': [16, 4, 6],
            'max_level': 2,
            'adapt': {
                'mode': 'explicit',
                'every_steps': 5,
                'liquid_surface': {
                    'level': 2,
                    'min_speed_m_s': 0.15,
                    'bounds_m': [0.0, 0.0, 0.0, 2.0, 0.4, 0.55],
                },
            },
        },
        'fluid': {
            'material': {'density_kg_m3': 1000.0, 'dynamic_viscosity_pa_s': 1.0e-3, 'bulk_modulus_pa': 2.0e7},
            'initial': {'kind': 'box', 'bounds_m': [0.0, 0.0, 0.0, 2.0, 0.4, 0.3], 'npp_cell': [2, 2, 2]},
        },
        'boundary': {
            'inlets': [{'plane': 'x_min', 'bounds_m': [0.0, 0.0, 0.0, 0.0, 0.4, 0.3], 'velocity_m_s': [0.8, 0.0, 0.0]}],
            'outlets': [{'plane': 'x_max', 'outlet_mode': 'pressure_zero'}],
        },
        'loads': {'gravity_m_s2': [0.0, 0.0, -9.81]},
        'time': {'end_s': 1.5, 'initial_dt_s': 2.0e-3},
        'output': {'frame_count': 25},
    },
}


def _axes_error(grid):
    if not isinstance(grid, dict) or 'axes_m' not in grid or isinstance(grid['axes_m'], dict):
        return None
    message = 'grid.axes_m 必须是按 x、y、z 分组的对象，例如 {x: [...], y: [...], z: [...]}。'
    issue = dict(code='INPUT_FIELD_TYPE_ERROR', path='grid.axes_m', pointer='/grid/axes_m',
                 expected='object', actual=type(grid['axes_m']).__name__, severity='error', message=message)
    return dict(ok=False, valid=False, status='invalid', code=issue['code'], summary=message, issues=[issue],
                field_corrections=[dict(wrong_path='grid.axes_m', canonical_path='grid.axes_m',
                                        example={k: [0.0, 1.0] for k in 'xyz'}, reason=message)])


def diagnose_common_parameter_mistakes(parameters: object) -> list[dict]:
    """Return deterministic 1-to-1 field corrections for legacy or hallucinated UnifiedCase keys."""
    if not isinstance(parameters, dict):
        return []
    corrections: list[dict] = []
    seen_wrong: set[str] = set()

    def add(wrong_path: str, canonical_path: str, reason: str, example: object) -> None:
        if wrong_path in seen_wrong:
            return
        seen_wrong.add(wrong_path)
        corrections.append({
            'wrong_path': wrong_path,
            'canonical_path': canonical_path,
            'reason': reason,
            'example': example,
        })

    # 1. Top-level phase & module aliases
    for wrong_top in ('solid', 'particles', 'soil', 'deformable'):
        if wrong_top in parameters:
            add(
                wrong_top,
                'mpm',
                f'统一求解器可变形固相顶层字段名为 `mpm`，不支持旧版或别名 `{wrong_top}`。',
                {
                    'material': {
                        'model': 'mohr_coulomb',
                        'density_kg_m3': 1900.0,
                        'E_pa': 3.0e7,
                        'nu': 0.3,
                        'mohr_coulomb': {'phi_deg': 30.0, 'cohesion_pa': 0.0},
                    },
                    'initial': {'kind': 'distribution', 'file': 'asset:deformable_particles'},
                },
            )
    for wrong_fluid in ('water', 'liquid'):
        if wrong_fluid in parameters:
            add(
                wrong_fluid,
                'fluid',
                f'统一求解器液相顶层字段名为 `fluid`，不支持 `{wrong_fluid}`。',
                {'material': {'density_kg_m3': 1000.0, 'bulk_modulus_pa': 2.0e7}, 'initial': {'kind': 'distribution', 'file': 'asset:fluid_particles'}},
            )
    for wrong_rigid in ('contact', 'rigid_bodies', 'rigid'):
        if wrong_rigid in parameters:
            add(
                wrong_rigid,
                'rigids',
                f'统一求解器刚体列表顶层字段名为 `rigids`（数组），不支持 `{wrong_rigid}`。',
                [{'id': 'pile', 'mesh': 'asset:rigid_pile_surface', 'motion': {'kind': 'fixed'}}],
            )
    if 'material' in parameters and 'mpm' not in parameters:
        add(
            'material',
            'mpm.material',
            '材料对象须置于 `mpm.material`（或 `mpm.regions[].material` / `fluid.material`），不能放在顶层。',
            {'model': 'linear_elastic', 'density_kg_m3': 2000.0, 'E_pa': 5.0e7, 'nu': 0.3},
        )
    for wrong_grid in ('domain', 'mesh', 'background_grid'):
        if wrong_grid in parameters:
            add(
                wrong_grid,
                'grid',
                f'背景网格顶层字段名为 `grid`，不支持 `{wrong_grid}`。',
                {'kind': 'octree', 'origin_m': [0.0, 0.0, 0.0], 'lengths_m': [1.0, 1.0, 1.0], 'cells': [16, 16, 16], 'max_level': 2, 'refinement': [{'level': 2, 'bounds_m': [0.25, 0.25, 0.25, 0.75, 0.75, 0.75]}]},
            )
    solver_top = parameters.get('solver')
    if isinstance(solver_top, dict) or (solver_top is not None and solver_top != 'coupled'):
        add(
            'solver',
            'time',
            '统一求解器时间与步长位于顶层 `time`（如 `time.end_s`, `time.initial_dt_s`），不支持旧版 `solver: {total_time, dt}` 对象。',
            {'end_s': 1.0, 'initial_dt_s': 1.0e-3},
        )

    # 2. Grid sub-keys
    grid = parameters.get('grid')
    if isinstance(grid, dict):
        for lx_key in ('Lx', 'Ly', 'Lz', 'size_m', 'extents_m', 'bounds_m'):
            if lx_key in grid:
                add(
                    f'grid.{lx_key}',
                    'grid.lengths_m',
                    '计算域各轴跨度须使用 `grid.lengths_m: [Lx, Ly, Lz]` 配合 `grid.origin_m: [x0, y0, z0]`。',
                    [1.0, 0.5, 0.8],
                )
        for nx_key in ('nx', 'ny', 'nz', 'resolution', 'n_cells'):
            if nx_key in grid:
                add(
                    f'grid.{nx_key}',
                    'grid.cells',
                    '网格各轴单元数须使用三元整型数组 `grid.cells: [nx, ny, nz]`。',
                    [16, 8, 12],
                )
        for dx_key in ('dx', 'spacing', 'spacing_m', 'cell_size_m', 'h'):
            if dx_key in grid:
                add(
                    f'grid.{dx_key}',
                    'grid.cells',
                    '统一求解器网格由 `origin_m` + `lengths_m` + `cells`（及 octree `max_level`）定义，不支持直接传 `dx`/`spacing`。',
                    {'kind': 'octree', 'origin_m': [0.0, 0.0, 0.0], 'lengths_m': [1.0, 1.0, 1.0], 'cells': [10, 10, 10], 'max_level': 2, 'refinement': [{'level': 2, 'bounds_m': [0.25, 0.25, 0.25, 0.75, 0.75, 0.75]}]},
                )
        if 'origin' in grid and 'origin_m' not in grid:
            add('grid.origin', 'grid.origin_m', '米制网格原点字段名为 `grid.origin_m`。', [0.0, 0.0, 0.0])
        raw_adapt = grid.get('adapt')
        if isinstance(raw_adapt, dict):
            raw_mode = str(raw_adapt.get('mode') or '').strip().lower()
            if raw_mode in ('first_principles', 'universal', 'zz_equidistribution', 'auto'):
                add(
                    'grid.adapt.mode',
                    'grid.adapt.mode',
                    f'八叉树自动默认 AMR 模式 `{raw_mode}` 已禁用，请改用 `mode: "explicit"` 并提供显式加密准则（contact_zones / liquid_surface / rigid_tip / refinement 等）。',
                    'explicit',
                )

    # 3. Solid / fluid material sub-keys
    def _inspect_solid_material(mat: object, prefix: str) -> None:
        if not isinstance(mat, dict):
            return
        for e_alias in ('youngs_modulus', 'youngs_modulus_pa', 'E', 'elastic_modulus', 'elastic_modulus_pa'):
            if e_alias in mat:
                add(
                    f'{prefix}.{e_alias}',
                    f'{prefix}.E_pa',
                    f'固体杨氏模量标准字段名为 `{prefix}.E_pa`（单位 Pa），不支持 `{e_alias}`。',
                    3.0e7,
                )
        for nu_alias in ('poissons_ratio', 'poisson_ratio', 'poisson'):
            if nu_alias in mat:
                add(f'{prefix}.{nu_alias}', f'{prefix}.nu', f'泊松比标准字段名为 `{prefix}.nu`。', 0.3)
        for rho_alias in ('density', 'rho', 'rho_kg_m3'):
            if rho_alias in mat:
                add(
                    f'{prefix}.{rho_alias}',
                    f'{prefix}.density_kg_m3',
                    f'密度标准字段名为 `{prefix}.density_kg_m3`（单位 kg/m³）。',
                    1900.0,
                )
        raw_model = str(mat.get('model') or '').strip().lower()
        sub_block = 'drucker_prager' if raw_model in ('drucker_prager', 'dp') else 'mohr_coulomb'
        for c_alias in ('cohesion', 'mc_cohesion', 'c_pa'):
            if c_alias in mat:
                add(
                    f'{prefix}.{c_alias}',
                    f'{prefix}.{sub_block}.cohesion_pa',
                    f'黏聚力标准字段名为嵌套路径 `{prefix}.{sub_block}.cohesion_pa`（单位 Pa）。',
                    0.0,
                )
        for phi_alias in ('friction_angle', 'friction_angle_deg', 'friction_deg', 'mc_phi_deg'):
            if phi_alias in mat:
                add(
                    f'{prefix}.{phi_alias}',
                    f'{prefix}.{sub_block}.phi_deg',
                    f'内摩擦角标准字段名为嵌套路径 `{prefix}.{sub_block}.phi_deg`（单位 °）。',
                    30.0,
                )
        for nested_name in ('mohr_coulomb', 'drucker_prager'):
            nested_obj = mat.get(nested_name)
            if isinstance(nested_obj, dict):
                for c_alias in ('cohesion', 'mc_cohesion', 'c_pa'):
                    if c_alias in nested_obj and nested_name == 'mohr_coulomb':
                        add(
                            f'{prefix}.{nested_name}.{c_alias}',
                            f'{prefix}.{nested_name}.cohesion_pa',
                            f'黏聚力标准字段名为 `{prefix}.{nested_name}.cohesion_pa`（单位 Pa）。',
                            0.0,
                        )
                for phi_alias in ('friction_angle', 'mc_phi_deg'):
                    if phi_alias in nested_obj:
                        add(
                            f'{prefix}.{nested_name}.{phi_alias}',
                            f'{prefix}.{nested_name}.phi_deg',
                            f'内摩擦角标准字段名为 `{prefix}.{nested_name}.phi_deg`（单位 °）。',
                            30.0,
                        )

    def _inspect_initial(init_obj: object, prefix: str) -> None:
        if not isinstance(init_obj, dict):
            return
        if 'box' in init_obj:
            add(
                f'{prefix}.box',
                f'{prefix}.bounds_m',
                '长方体初始域须写为 `{"kind": "box", "bounds_m": [xmin,ymin,zmin,xmax,ymax,zmax]}`。',
                {'kind': 'box', 'bounds_m': [0.0, 0.0, 0.0, 1.0, 0.5, 0.4], 'npp_cell': [2, 2, 2]},
            )
        if 'bounds' in init_obj and 'bounds_m' not in init_obj:
            add(f'{prefix}.bounds', f'{prefix}.bounds_m', '米制包围盒字段名为 `bounds_m`（6 元素列表）。', [0.0, 0.0, 0.0, 1.0, 0.5, 0.4])
        for f_alias in ('asset', 'npz', 'particles_file', 'path'):
            if f_alias in init_obj:
                add(
                    f'{prefix}.{f_alias}',
                    f'{prefix}.file',
                    '离散粒子资产引用须写为 `{"kind": "distribution", "file": "asset:<role_tag>"}`。',
                    'asset:deformable_particles',
                )

    mpm = parameters.get('mpm')
    if isinstance(mpm, dict):
        _inspect_solid_material(mpm.get('material'), 'mpm.material')
        _inspect_initial(mpm.get('initial'), 'mpm.initial')
        if isinstance(mpm.get('regions'), list):
            for r_idx, reg in enumerate(mpm['regions']):
                if isinstance(reg, dict):
                    _inspect_solid_material(reg.get('material'), f'mpm.regions[{r_idx}].material')
    if isinstance(parameters.get('material'), dict):
        _inspect_solid_material(parameters.get('material'), 'mpm.material')

    fluid = parameters.get('fluid')
    if isinstance(fluid, dict):
        fmat = fluid.get('material')
        if isinstance(fmat, dict):
            for rho_alias in ('density', 'rho', 'rho_kg_m3'):
                if rho_alias in fmat:
                    add(f'fluid.material.{rho_alias}', 'fluid.material.density_kg_m3', '流体密度标准字段名为 `fluid.material.density_kg_m3`。', 1000.0)
            for mu_alias in ('viscosity', 'viscosity_pa_s', 'dynamic_viscosity', 'mu'):
                if mu_alias in fmat:
                    add(
                        f'fluid.material.{mu_alias}',
                        'fluid.material.dynamic_viscosity_pa_s',
                        '流体动力黏度标准字段名为 `fluid.material.dynamic_viscosity_pa_s`（单位 Pa·s）。',
                        1.0e-3,
                    )
            for k_alias in ('bulk_modulus', 'K', 'K_pa'):
                if k_alias in fmat:
                    add(f'fluid.material.{k_alias}', 'fluid.material.bulk_modulus_pa', '流体体积模量标准字段名为 `fluid.material.bulk_modulus_pa`（单位 Pa）。', 2.0e7)
        _inspect_initial(fluid.get('initial'), 'fluid.initial')

    # 4. Rigids sub-keys
    rigids = parameters.get('rigids')
    if isinstance(rigids, list):
        for idx, body in enumerate(rigids):
            if not isinstance(body, dict):
                continue
            if 'name' in body and 'id' not in body:
                add(f'rigids[{idx}].name', f'rigids[{idx}].id', '刚体标识符必填字段名为 `id` 而非 `name`。', str(body['name']))
            for m_alias in ('file', 'geometry', 'asset', 'surface'):
                if m_alias in body and 'mesh' not in body:
                    add(
                        f'rigids[{idx}].{m_alias}',
                        f'rigids[{idx}].mesh',
                        '刚体水密网格引用必填字段名为 `mesh: "asset:<role_tag>"`。',
                        'asset:rigid_surface',
                    )
            for p_alias in ('pose', 'position_m', 'translation_m', 'orientation', 'euler_deg', 'rotation_deg', 'rotation_quat_wxyz'):
                if p_alias in body:
                    add(
                        f'rigids[{idx}].{p_alias}',
                        f'rigids[{idx}].initial_pose',
                        '刚体初始位姿须置于 `initial_pose: {translation_m: [x,y,z], quaternion_wxyz: [w,x,y,z]}`。',
                        {'translation_m': [0.0, 0.0, 0.0], 'quaternion_wxyz': [1.0, 0.0, 0.0, 0.0]},
                    )
            init_pose = body.get('initial_pose')
            if isinstance(init_pose, dict):
                for q_alias in ('rotation_quat_wxyz', 'quaternion', 'quat_wxyz', 'euler_deg', 'rotation_deg'):
                    if q_alias in init_pose:
                        add(
                            f'rigids[{idx}].initial_pose.{q_alias}',
                            f'rigids[{idx}].initial_pose.quaternion_wxyz',
                            '刚体初始旋转须使用四元数 `initial_pose.quaternion_wxyz: [w, x, y, z]`。',
                            [1.0, 0.0, 0.0, 0.0],
                        )
                for t_alias in ('position_m', 'offset_m', 'translation'):
                    if t_alias in init_pose:
                        add(
                            f'rigids[{idx}].initial_pose.{t_alias}',
                            f'rigids[{idx}].initial_pose.translation_m',
                            '刚体初始平移须使用 `initial_pose.translation_m: [tx, ty, tz]`（单位 m）。',
                            [0.0, 0.0, 0.0],
                        )
            mot_obj = body.get('motion')
            if isinstance(mot_obj, dict):
                if mot_obj.get('kind') in ('free_6dof', '6dof'):
                    add(
                        f'rigids[{idx}].motion.kind',
                        f'rigids[{idx}].motion.kind',
                        '自由 6-DOF 动力学刚体在统一求解器中的运动类型枚举值为 `kind: "dynamic"`（不支持 `"free_6dof"`）。',
                        'dynamic',
                    )
                if 'inertia_diag_kg_m2' in mot_obj:
                    add(
                        f'rigids[{idx}].motion.inertia_diag_kg_m2',
                        f'rigids[{idx}].motion.inertia_kg_m2',
                        '刚体转动惯量标准字段名为 `inertia_kg_m2`（支持 3 元主对角或 9 元对称正定矩阵）。',
                        [10.0, 10.0, 10.0],
                    )

    # 5. Loads, time & boundary sub-keys
    loads = parameters.get('loads')
    if isinstance(loads, dict):
        for g_alias in ('gravity', 'body_acceleration', 'g', 'acceleration_m_s2'):
            if g_alias in loads:
                add(f'loads.{g_alias}', 'loads.gravity_m_s2', '重力加速度向量标准字段名为 `loads.gravity_m_s2: [gx, gy, gz]`。', [0.0, 0.0, -9.81])
        geostatic_obj = loads.get('geostatic')
        if isinstance(geostatic_obj, dict):
            if 'enabled' in geostatic_obj:
                add(
                    'loads.geostatic.enabled',
                    'loads.geostatic.enable',
                    '地应力平衡启用开关标准字段名为 `loads.geostatic.enable`（布尔值），不支持 `enabled`。',
                    True,
                )
            if 'rebalance_steps' in geostatic_obj:
                add(
                    'loads.geostatic.rebalance_steps',
                    'loads.geostatic.rebalance_time',
                    '统一求解器按物理时长 `loads.geostatic.rebalance_time`（单位 s，适用于纯固相和流固耦合自重平衡）控制，不支持 `rebalance_steps`。',
                    0.2,
                )
    if 'gravity_m_s2' in parameters or 'gravity' in parameters:
        wrong_g = 'gravity_m_s2' if 'gravity_m_s2' in parameters else 'gravity'
        add(wrong_g, 'loads.gravity_m_s2', '重力配置须置于顶层 `loads: {"gravity_m_s2": [0, 0, -9.81]}` 内。', {'gravity_m_s2': [0.0, 0.0, -9.81]})

    time_obj = parameters.get('time')
    if isinstance(time_obj, dict):
        for t_end_alias in ('total_time', 'duration_s', 't_end', 'end_time_s', 'end_time', 'duration'):
            if t_end_alias in time_obj:
                add(f'time.{t_end_alias}', 'time.end_s', '总物理时长必填字段名为 `time.end_s`（单位 s）。', 1.0)
        for dt_alias in ('dt', 'dt_s', 'time_step_s', 'step_size_s'):
            if dt_alias in time_obj:
                add(f'time.{dt_alias}', 'time.initial_dt_s', '初始时间步长字段名为 `time.initial_dt_s`（可选配合 `max_dt_s`）。', 1.0e-3)

    boundary = parameters.get('boundary')
    if isinstance(boundary, dict):
        if isinstance(boundary.get('faces'), dict):
            add(
                'boundary.faces',
                'boundary.walls',
                '外边界固壁/滑移约束请使用列表 `boundary.walls`（如 `["x_sides","y_sides","z_min"]` 或 `[{"plane":"z_min","axes":["x","y","z"]}]`），`boundary.faces` 亦须为对象数组而非字典映射。',
                [{'plane': 'z_min', 'axes': ['x', 'y', 'z']}, {'plane': 'x_min', 'axes': ['x']}],
            )
        for w_alias in ('fixed_planes', 'slip_planes'):
            if w_alias in boundary:
                add(f'boundary.{w_alias}', 'boundary.walls', '外边界固壁/滑移约束在统一求解器中使用 `boundary.walls` 或 `boundary.faces`。', [{'plane': 'z_min', 'axes': ['x', 'y', 'z']}])
        for out_alias in ('outlet_planes', 'open_planes'):
            if out_alias in boundary:
                add(f'boundary.{out_alias}', 'boundary.outlets', '自由或定压出口须使用 `boundary.outlets` 列表。', [{'plane': 'x_max', 'outlet_mode': 'pressure_zero'}])
        if 'inlet_planes' in boundary:
            add('boundary.inlet_planes', 'boundary.inlets', '速度或流量入口须使用 `boundary.inlets` 列表。', [{'plane': 'x_min', 'velocity_m_s': [1.0, 0.0, 0.0]}])

    if isinstance(grid, dict) and isinstance(grid.get('adapt'), dict):
        for band_path, bands in _iter_adapt_bands(grid['adapt']):
            normalized = _sort_unambiguous_bands(bands)
            if normalized is not None:
                add(
                    band_path,
                    band_path,
                    '八叉树加密带 `bands` 须按 `level` 严格升序排列（外粗内细，对应 `distance_m` 递减）。',
                    normalized,
                )

    return corrections


def _iter_adapt_bands(adapt: dict):
    """Yield (dot_path, bands_list) for band-bearing blocks inside grid.adapt."""
    for key in ('contact_zones', 'rigid_surfaces', 'rigid_surface', 'rigid_tip', 'liquid_surface', 'surface'):
        raw = adapt.get(key)
        if isinstance(raw, dict):
            bands = raw.get('bands')
            if isinstance(bands, list) and len(bands) >= 2:
                yield f'grid.adapt.{key}.bands', bands
        elif isinstance(raw, list):
            for idx, item in enumerate(raw):
                if isinstance(item, dict):
                    bands = item.get('bands')
                    if isinstance(bands, list) and len(bands) >= 2:
                        yield f'grid.adapt.{key}[{idx}].bands', bands


def _sort_unambiguous_bands(bands: list) -> list[dict] | None:
    """Return level-ascending copy if bands have distinct levels, are out-of-order, and strictly decrease in distance."""
    if not isinstance(bands, list) or len(bands) < 2:
        return None
    parsed: list[tuple[int, float, dict]] = []
    for item in bands:
        if not isinstance(item, dict):
            return None
        lvl = item.get('level')
        if type(lvl) is not int or lvl < 1:
            return None
        dist_key = 'distance_m' if 'distance_m' in item else ('radius_m' if 'radius_m' in item else None)
        if dist_key is None:
            return None
        dist = item.get(dist_key)
        if isinstance(dist, bool) or not isinstance(dist, (int, float)) or not math.isfinite(float(dist)) or float(dist) <= 0.0:
            return None
        parsed.append((lvl, float(dist), item))
    levels = [row[0] for row in parsed]
    if len(set(levels)) != len(levels):
        return None
    if all(a < b for a, b in zip(levels, levels[1:])):
        return None
    ordered = sorted(parsed, key=lambda row: row[0])
    dists = [row[1] for row in ordered]
    if not all(d1 > d2 for d1, d2 in zip(dists, dists[1:])):
        return None
    return [dict(row[2]) for row in ordered]


def _normalize_unambiguous_adapt_bands(grid_cfg: dict) -> bool:
    """In-place normalize unambiguous out-of-order bands inside grid_cfg['adapt'] to ascending level order."""
    if not isinstance(grid_cfg, dict):
        return False
    adapt = grid_cfg.get('adapt')
    if not isinstance(adapt, dict):
        return False
    changed = False
    for key in ('contact_zones', 'rigid_surfaces', 'rigid_surface', 'rigid_tip', 'liquid_surface', 'surface'):
        raw = adapt.get(key)
        blocks = [raw] if isinstance(raw, dict) else ([item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else [])
        for blk in blocks:
            bands = blk.get('bands')
            sorted_bands = _sort_unambiguous_bands(bands) if isinstance(bands, list) else None
            if sorted_bands is not None:
                blk['bands'] = sorted_bands
                changed = True
    return changed


def _distribution_fields(path):
    """Read bounded NPY headers only, except for the scalar version."""
    import zipfile
    import numpy as np

    required = {'version', 'positions', 'mass', 'volume', 'particle_id'}
    optional = {'domain_sizes', 'width', 'domain_origin_m', 'format', 'reference_box',
                'velocity', 'coordinate_frame'}
    fields = {}
    with zipfile.ZipFile(path) as archive:
        names = {n.removesuffix('.npy') for n in archive.namelist()}
        legacy = {'px0', 'py0', 'pz0', 'mass', 'particle_id'} <= names and bool({'volume', 'vol0'} & names) and (
            'domain_sizes' in names or {'size_x', 'size_y', 'size_z'} <= names)
        problems = []
        if not legacy:
            if required - names:
                problems.append('缺少 ' + ', '.join(sorted(required - names)))
            if names - required - optional:
                problems.append('额外字段 ' + ', '.join(sorted(names - required - optional)[:12])[:300])
            if {'domain_sizes', 'width'} <= names:
                problems.append('domain_sizes 与 width 只能选一项')
        shapes = {}
        for key in sorted(names & (required | optional | {'px0', 'py0', 'pz0', 'vol0', 'size_x', 'size_y', 'size_z'})):
            with archive.open(key + '.npy') as stream:
                version = np.lib.format.read_magic(stream)
                reader = {(1, 0): np.lib.format.read_array_header_1_0,
                          (2, 0): np.lib.format.read_array_header_2_0 }.get(version)
                if reader is None:
                    continue
                shape, _, dtype = reader(stream)
                fields[key] = f'{dtype} {shape}'
                shapes[key] = shape
                if key == 'particle_id' and dtype.kind not in 'iu':
                    problems.append('particle_id 应为整数')
                if key == 'version' and not legacy:
                    value = None
                    if not shape and dtype.kind in 'iu':
                        value = int(np.frombuffer(stream.read(dtype.itemsize), dtype=dtype, count=1)[0])
                        fields[key] += f' = {value}'
                    if value != 1:
                        problems.append('version 应为零维整数 1')
        mass = shapes.get('mass')
        if mass is not None and len(mass) != 1:
            problems.append('mass 应为粒子向量')
        elif mass and not legacy:
            matrix = (mass[0], 3)
            for key in ('positions', 'domain_sizes', 'velocity', 'volume', 'particle_id', 'width'):
                allowed = (mass, matrix) if key == 'width' else ((mass,) if key in ('volume', 'particle_id') else (matrix,))
                if key in shapes and shapes[key] not in allowed:
                    problems.append(f'{key} 形状应为 {allowed}')
        if not problems:
            return None
        return '；'.join(problems) + '。实际字段：' + ', '.join(f'{k}: {v}' for k, v in fields.items())


def _distribution_files(root, parameters, **sources):
    from . import input_preview

    if not isinstance(parameters, dict):
        return
    for phase in ('mpm', 'fluid'):
        block = parameters.get(phase)
        if not isinstance(block, dict):
            continue
        targets = [(f'{phase}.initial', block.get('initial'))]
        regions = block.get('regions')
        if isinstance(regions, list):
            targets.extend((f'{phase}.regions[{i}].initial', r['initial'] if isinstance(r.get('initial'), dict) else r)
                           for i, r in enumerate(regions) if isinstance(r, dict))
        for phase_path, entry in targets:
            if isinstance(entry, dict) and isinstance(entry.get('file'), str):
                ref = entry['file'].strip()
                path = input_preview._resolve_distribution_file(root, ref, **sources)
                if path and path.suffix.lower() == '.npz' and path.is_file():
                    yield phase_path, entry, ref, path


def _diagnose_npz_fields(root, parameters, **sources):
    issues = []
    for phase_path, _, file_ref, npz_path in _distribution_files(root, parameters, **sources):
        try:
            fields = _distribution_fields(npz_path)
        except Exception:
            # Diagnostics must never replace the native rejection.
            fields = None
        if fields:
            issues.append(dict(code='NPZ_FIELDS', severity='error', path=phase_path + '.file',
                               message=f'{phase_path}.file ({file_ref})：{fields}',
                               hint='请核对初始粒子分布布局并重新登记。'))
    return issues


def _diagnose_npz_double_origin_offset(
    root: Path,
    parameters: object,
    *,
    asset_sources: dict | None = None,
    document_assets: list[dict] | None = None,
    input_path: str | None = None,
) -> tuple[list[dict], list[dict]]:
    """Detect external .npz files storing world-coordinate positions alongside non-zero domain_origin_m."""
    if not isinstance(parameters, dict):
        return [], []
    from . import input_preview
    import numpy as np

    dom = input_preview.domain(parameters)
    if dom is not None:
        grid_lo = np.asarray(dom[0], dtype=np.float64)
        grid_hi = np.asarray(dom[1], dtype=np.float64)
        tol = 1.0e-6 * max(
            1.0,
            float(np.max(grid_hi - grid_lo)),
            float(np.max(np.abs(grid_lo))),
            float(np.max(np.abs(grid_hi))),
        )

    issues: list[dict] = []
    corrections: list[dict] = []
    for phase_path, entry, file_ref, npz_path in _distribution_files(
        root, parameters, asset_sources=asset_sources, document_assets=document_assets, input_path=input_path,
    ):
        if dom is None:
            continue
        explicit_world_frame = False
        explicit_local_frame = False
        try:
            with np.load(npz_path, allow_pickle=False) as data:
                if 'domain_origin_m' not in data.files:
                    continue
                origin = np.asarray(data['domain_origin_m'], dtype=np.float64)
                if origin.shape != (3,) or not np.isfinite(origin).all():
                    continue
                if float(np.linalg.norm(origin)) <= 1.0e-12:
                    continue
                if 'coordinate_frame' in data.files:
                    cf_arr = np.asarray(data['coordinate_frame'])
                    if cf_arr.size == 1:
                        cf_raw = cf_arr.reshape(-1)[0]
                        if isinstance(cf_raw, (bytes, np.bytes_)):
                            cf_str = cf_raw.decode('utf-8', errors='ignore').strip().lower()
                        else:
                            cf_str = str(cf_raw).strip().lower()
                        explicit_world_frame = cf_str == 'world'
                        explicit_local_frame = cf_str == 'local'
                columns = ('px0', 'py0', 'pz0')
                if set(columns).issubset(data.files):
                    pts = np.column_stack([data[k] for k in columns]).astype(np.float64, copy=False)
                else:
                    key = next((k for k in ('positions', 'pos', 'coordinates', 'coords', 'positions_m', 'points', 'x') if k in data.files), None)
                    if not key:
                        continue
                    raw = data[key]
                    if raw.ndim != 2 or raw.shape[1] != 3 or raw.dtype.kind not in 'iuf':
                        continue
                    pts = raw.astype(np.float64, copy=False)
                if len(pts) == 0 or not np.isfinite(pts).all():
                    continue
                ref_raw = entry.get('reference_bounds_m')
                if ref_raw is None and 'reference_bounds_m' in data.files:
                    ref_raw = data['reference_bounds_m']
                if ref_raw is None and 'reference_box' in data.files:
                    ref_raw = data['reference_box']
        except (OSError, ValueError, KeyError):
            continue

        raw_lo = pts.min(axis=0)
        raw_hi = pts.max(axis=0)
        shifted_lo = raw_lo + origin
        shifted_hi = raw_hi + origin
        shifted_outside = bool(np.any(shifted_lo < grid_lo - tol) or np.any(shifted_hi > grid_hi + tol))
        if not shifted_outside:
            continue
        raw_inside_grid = bool(np.all(raw_lo >= grid_lo - tol) and np.all(raw_hi <= grid_hi + tol))
        if not raw_inside_grid:
            continue

        raw_matches_ref = False
        shifted_matches_ref = False
        if ref_raw is not None:
            try:
                ref_arr = np.asarray(ref_raw, dtype=np.float64).reshape(-1)
                if ref_arr.size == 6 and np.isfinite(ref_arr).all():
                    raw_b = np.concatenate((raw_lo, raw_hi))
                    sh_b = np.concatenate((shifted_lo, shifted_hi))
                    ref_span = max(1.0, float(np.max(np.abs(ref_arr[3:] - ref_arr[:3]))))
                    raw_err = float(np.max(np.abs(raw_b - ref_arr)))
                    sh_err = float(np.max(np.abs(sh_b - ref_arr)))
                    raw_matches_ref = (raw_err + tol < sh_err) and (raw_err <= 0.15 * ref_span)
                    shifted_matches_ref = (sh_err + tol < raw_err) and (sh_err <= 0.15 * ref_span)
            except (ValueError, TypeError):
                raw_matches_ref = False
                shifted_matches_ref = False

        grid_span_norm = max(float(np.linalg.norm(grid_hi - grid_lo)), 1.0e-9)
        grid_lo_norm = float(np.linalg.norm(grid_lo))
        origin_norm = float(np.linalg.norm(origin))
        raw_lo_norm = float(np.linalg.norm(raw_lo))
        raw_lo_to_grid_lo = float(np.linalg.norm(raw_lo - grid_lo))
        world_origin_echoed = (
            not explicit_local_frame
            and not shifted_matches_ref
            and origin_norm > tol
            and grid_lo_norm > tol
            and float(np.linalg.norm(origin - grid_lo)) <= 0.15 * grid_span_norm
            and raw_lo_norm >= max(10.0 * tol, 0.25 * grid_lo_norm)
            and raw_lo_to_grid_lo <= 1.05 * raw_lo_norm
            and raw_lo_to_grid_lo <= 0.35 * grid_span_norm
        )

        if not (explicit_world_frame or raw_matches_ref or world_origin_echoed):
            continue

        raw_bounds = [round(float(v), 6) for v in (*raw_lo.tolist(), *raw_hi.tolist())]
        shifted_bounds = [round(float(v), 6) for v in (*shifted_lo.tolist(), *shifted_hi.tolist())]
        grid_bounds = [round(float(v), 6) for v in (*grid_lo.tolist(), *grid_hi.tolist())]
        origin_list = [round(float(v), 6) for v in origin.tolist()]
        msg = (
            f'检测到外部粒子文件 {file_ref} 存在双倍坐标原点偏移（double domain_origin_m）：'
            f'文件内 positions 范围 {raw_bounds} 本身已是世界坐标并落在网格域 {grid_bounds} 内，'
            f'但同时写入了非零 domain_origin_m={origin_list}，导致求解器叠加 positions + domain_origin_m '
            f'后整体平移至 {shifted_bounds} 越界。'
        )
        hint = (
            '修复方法：将该 .npz 文件中的 domain_origin_m 设为 [0.0, 0.0, 0.0]'
            '（保留世界坐标 positions 并可附带 coordinate_frame="world"），'
            '或将 positions 减去 domain_origin_m 改存相对网格原点的局部坐标后重新导入/校验。'
        )
        issues.append({
            'code': 'NPZ_DOUBLE_ORIGIN_OFFSET',
            'severity': 'error',
            'pointer': f'/document/parameters/{phase_path.replace(".", "/")}/file',
            'file': file_ref,
            'domain_origin_m': origin_list,
            'raw_positions_bounds_m': raw_bounds,
            'shifted_positions_bounds_m': shifted_bounds,
            'grid_bounds_m': grid_bounds,
            'message': msg,
            'hint': hint,
        })
        corrections.append({
            'wrong_path': f'{phase_path}.file (npz.domain_origin_m)',
            'canonical_path': 'npz.domain_origin_m = [0.0, 0.0, 0.0]',
            'reason': msg + ' ' + hint,
            'example': {'domain_origin_m': [0.0, 0.0, 0.0], 'coordinate_frame': 'world'},
        })
    return issues, corrections


def classify_fluid_boundary_ports(parameters: object, domain_bounds_m: list[float] | None = None) -> dict:
    """Classify exterior full-face open planes, exterior local windows, and interior arbitrary ports."""
    if not isinstance(parameters, dict):
        return {
            'ports': [],
            'full_outlet_planes': [],
            'window_outlet_planes': [],
            'full_inlet_planes': [],
            'window_inlet_planes': [],
            'interior_inlets': [],
            'interior_outlets': [],
        }
    from particraft_preprocessing.boundary_ports import classify_boundary_ports
    return classify_boundary_ports(parameters, domain_bounds_m)


def evaluate_modeling_guardrails(parameters: object) -> list[dict]:
    """Return non-blocking engineering modeling advisories for common physical pitfalls."""
    if not isinstance(parameters, dict):
        return []
    advisories: list[dict] = []

    stages = parameters.get('stages')
    has_excavation_stage = False
    has_reset_displacement = False
    if isinstance(stages, list) and len(stages) >= 1:
        prev_active: set[str] | None = None
        for stage in stages:
            if not isinstance(stage, dict):
                continue
            if stage.get('reset_displacement') is True:
                has_reset_displacement = True
            for exc_key in ('remove_regions', 'deactivate_regions', 'excavate_regions', 'removed_regions'):
                val = stage.get(exc_key)
                if isinstance(val, list) and len(val) > 0:
                    has_excavation_stage = True
            if stage.get('excavate') is True:
                has_excavation_stage = True
            active_regs = stage.get('active_regions')
            if isinstance(active_regs, list):
                cur_set = {str(x) for x in active_regs}
                if prev_active is not None and len(prev_active - cur_set) > 0:
                    has_excavation_stage = True
                prev_active = cur_set

    loads = parameters.get('loads') if isinstance(parameters.get('loads'), dict) else {}
    geostatic = loads.get('geostatic') if isinstance(loads.get('geostatic'), dict) else {}
    geostatic_enabled = (
        geostatic.get('enable') is True
        or geostatic.get('enabled') is True
        or loads.get('geostatic') is True
    )
    mpm_cfg = parameters.get('mpm') if isinstance(parameters.get('mpm'), dict) else {}
    has_initial_stress = bool(mpm_cfg.get('initial_stress') or parameters.get('initial_stress'))

    if has_excavation_stage and not (geostatic_enabled or has_reset_displacement or has_initial_stress):
        advisories.append(dict(
            code='GEOSTATIC_EQUILIBRIUM_RECOMMENDED',
            severity='warning',
            message=ENGINEERING_GUARDRAILS['geotechnical_staged_excavation'],
        ))

    split_cfg = mpm_cfg.get('split')
    split_enabled = (split_cfg is True) or (isinstance(split_cfg, dict) and split_cfg.get('enabled', True) is not False)
    if split_enabled:
        advisories.append(dict(
            code='MPM_SPLIT_CAPABILITY_BOUNDARY',
            severity='info',
            message=ENGINEERING_GUARDRAILS['brittle_fracture_boundary'],
        ))

    # 1. OCTREE_UNBOUNDED_SURFACE_RISK
    grid_cfg = parameters.get('grid') if isinstance(parameters.get('grid'), dict) else {}
    if grid_cfg.get('kind') == 'octree':
        raw_max_lvl = grid_cfg.get('max_level', 1)
        max_lvl = int(raw_max_lvl) if isinstance(raw_max_lvl, int) and not isinstance(raw_max_lvl, bool) else 1
        adapt_cfg = grid_cfg.get('adapt') if isinstance(grid_cfg.get('adapt'), dict) else {}
        if max_lvl >= 1 and adapt_cfg.get('enabled') is not False:
            for surf_key in ('surface', 'liquid_surface'):
                surf = adapt_cfg.get(surf_key)
                if not isinstance(surf, dict) or surf.get('enabled') is False:
                    continue
                has_window = any(surf.get(k) is not None for k in ('bounds_m', 'xy_bounds_m', 'cylinder'))
                raw_min_spd = surf.get('min_speed_m_s')
                has_speed_gate = (
                    isinstance(raw_min_spd, (int, float))
                    and not isinstance(raw_min_spd, bool)
                    and math.isfinite(float(raw_min_spd))
                    and float(raw_min_spd) > 0.0
                )
                if not has_window and (not has_speed_gate or surf.get('bootstrap_t0') is True):
                    advisories.append(dict(
                        code='OCTREE_UNBOUNDED_SURFACE_RISK',
                        severity='warning',
                        message=(
                            f'八叉树 grid.adapt.{surf_key} 未设置空间窗口（bounds_m/xy_bounds_m/cylinder）且无有效速度门控（min_speed_m_s > 0），'
                            '静水或大域液面可能全场加密导致叶子数激增；建议补充关注窗口与 min_speed_m_s（如 0.15 m/s）。'
                        ),
                    ))
                    break

    # 2. COUPLED_DRY_DENSITY_SANITY
    fluid_cfg = parameters.get('fluid') if isinstance(parameters.get('fluid'), dict) else None
    coupling_cfg = parameters.get('coupling') if isinstance(parameters.get('coupling'), dict) else None
    if mpm_cfg and (coupling_cfg or {}).get('impermeable') is not True and (fluid_cfg is not None or coupling_cfg is not None):
        raw_n0 = None
        if isinstance(coupling_cfg, dict) and coupling_cfg.get('porosity') is not None:
            raw_n0 = coupling_cfg.get('porosity')
        elif isinstance(mpm_cfg.get('material'), dict) and mpm_cfg['material'].get('porosity') is not None:
            raw_n0 = mpm_cfg['material'].get('porosity')
        n0 = float(raw_n0) if isinstance(raw_n0, (int, float)) and not isinstance(raw_n0, bool) and 0.0 < float(raw_n0) < 0.95 else 0.40
        mat_candidates: list[tuple[str, dict]] = []
        if isinstance(mpm_cfg.get('material'), dict):
            mat_candidates.append(('mpm.material', mpm_cfg['material']))
        if isinstance(mpm_cfg.get('regions'), list):
            for r_i, reg in enumerate(mpm_cfg['regions']):
                if isinstance(reg, dict) and reg.get('impermeable') is not True and isinstance(reg.get('material'), dict):
                    mat_candidates.append((f'mpm.regions[{r_i}].material', reg['material']))
        for mat_path, mat_obj in mat_candidates:
            raw_rho = mat_obj.get('density_kg_m3')
            if not isinstance(raw_rho, (int, float)) or isinstance(raw_rho, bool) or not math.isfinite(float(raw_rho)):
                continue
            rho_d = float(raw_rho)
            implied_rho_s = rho_d / max(1.0 - n0, 1.0e-6)
            if implied_rho_s > 3100.0 or (rho_d >= 2300.0 and n0 >= 0.20):
                advisories.append(dict(
                    code='COUPLED_DRY_DENSITY_SANITY',
                    severity='warning',
                    path=f'{mat_path}.density_kg_m3',
                    density_kg_m3=rho_d,
                    porosity=n0,
                    implied_grain_density_kg_m3=round(implied_rho_s, 1),
                    message=(
                        f'Biot 流固耦合中 {mat_path}.density_kg_m3={rho_d:g} kg/m³ 须为干骨架表观密度 ρ_d=(1-n₀)ρ_s'
                        f'（按孔隙率 n₀={n0:g} 推算颗粒真密度 ρ_s≈{implied_rho_s:.0f} kg/m³ 偏高）；'
                        '请核实是否误填土颗粒真密度或饱和总密度，避免水相重力被重复计入。'
                    ),
                ))
                break
    return advisories


def _solver_lock():
    base = Path(__file__).resolve().parents[4]
    configured = os.environ.get('PARTICRAFT_RUNTIME_ROOT')
    if configured and not (Path(configured) / 'mpm-runtime.lock.json').is_file():
        raise ValueError('指定的产品运行时缺少默认求解器安装锁。')
    candidates = ([Path(configured) / 'mpm-runtime.lock.json'] if configured else [])
    candidates += [base / 'mpm-runtime.lock.json', base / 'packaging/windows/mpm-runtime.lock.json']
    for path in candidates:
        if path.is_file():
            raw = path.read_bytes()
            lock = json.loads(raw.decode('utf-8-sig'))
            if not isinstance(lock, dict) or not isinstance(lock.get('solver'), dict):
                raise ValueError('默认求解器安装锁缺少有效身份。')
            value = lock['solver']
            if value.get('id') not in SUPPORTED_SOLVER_IDS or not all(value.get(k) for k in ('version', 'build')):
                raise ValueError('默认求解器安装锁缺少精确版本或构建身份。')
            return dict(solver={key: value[key] for key in ('id', 'version', 'build')},
                        delivery_revision=lock.get('delivery_revision'),
                        descriptor_revision=lock.get('descriptor_revision'),
                        source=dict(kind='product_lock', path=str(path), sha256=hashlib.sha256(raw).hexdigest()))
    raise ValueError('找不到默认求解器安装锁，请检查产品运行时。')


def _pinned_solver():
    return _solver_lock()['solver']


PINNED_SOLVER_LOCK = _solver_lock()
PINNED_SOLVER = PINNED_SOLVER_LOCK['solver']


def service_unavailable_context(error):
    """Explain an outage using only the selected product lock, without discovery."""
    from tianix_solver_sdk.solver_discovery import (
        build_cuda_runtime_missing_payload,
        build_cuda_unavailable_hardware_payload,
        diagnose_local_cuda_runtime,
        discover_unified_solver_entry,
        looks_like_cuda_runtime_missing_text,
    )

    try:
        current = _solver_lock()
        current['verified'] = True
    except (OSError, ValueError, KeyError, TypeError) as lock_error:
        current = dict(PINNED_SOLVER_LOCK, verified=False, read_error=str(lock_error))
    details = error.details if isinstance(error.details, dict) else {}
    raw_solver_url = (os.environ.get('TIANIX_SOLVER_URL') or '').strip()
    raw_api_url = (os.environ.get('SOLVER_API_URL') or '').strip()
    is_remote = _is_remote_solver_url(raw_solver_url) or _is_remote_solver_url(raw_api_url)
    external = bool(raw_solver_url) or is_remote
    raw_reason = details.get('upstream_reason') or details.get('reason') or str(error)
    local_diag = None
    if not external:
        local_diag = diagnose_local_cuda_runtime(
            solver_entry=discover_unified_solver_entry(env=os.environ),
            env=os.environ,
            runtime_root=os.environ.get('PARTICRAFT_RUNTIME_ROOT'),
        )
    if (
        not external
        and local_diag is not None
        and local_diag.get('status') not in ('unsupported', 'driver-outdated', 'driver-unavailable')
        and local_diag.get('error_code') == 'cuda_runtime_missing'
    ):
        cuda_payload = build_cuda_runtime_missing_payload(
            local_diag,
            upstream_reason=str(raw_reason),
        )
        return dict(
            **cuda_payload,
            error=cuda_payload['message'],
            availability='cuda_setup_required',
            reason=raw_reason,
            current_solver=current,
            loaded_solver=dict(PINNED_SOLVER),
            capability_evidence=dict(
                verified=False,
                source='当前服务，或与当前安装锁身份和摘要匹配的已安装descriptor及其引用资料。',
                limitation='本机缺少 CUDA 12 计算运行时组件，并非求解器服务故障。',
            ),
            can_continue=[
                '先向用户明确说明本机已检测到 NVIDIA GPU、仅缺少本地/共享 CUDA 12 运行时（预计下载约 1.57 GB），并询问是否协助下载配置。',
                '征得用户明确同意后，调用 configure_compute_environment(action="setup_cuda") 下载并校验共享 CUDA 12 运行时。',
                '下载与自检完成后立即热生效，无需重启软件，即可直接继续校验与提交求解。',
            ],
            must_not=[
                '严禁未经用户明确同意直接静默调用 configure_compute_environment(action="setup_cuda") 下载文件。',
                '不得笼统告知用户“求解器服务不可用”或要求重启软件。',
            ],
            recovery=dict(
                service_mode='studio_managed',
                instruction=cuda_payload['message'],
                retry_condition='用户确认并完成共享 CUDA 12 运行时下载与自检后立即热生效，无需重启软件即可重试原操作。',
                automatic_retry_scheduled=False,
                restart_required=False,
                submission='检查重试不授权新计算；提交响应不明时保留原validation与幂等键核对，不能另建重复作业。',
            ),
        )
    base_context = dict(
        availability='unavailable',
        reason=details.get('reason') or str(error),
        current_solver=current,
        loaded_solver=dict(PINNED_SOLVER),
        capability_evidence=dict(verified=False,
            source='当前服务，或与当前安装锁身份和摘要匹配的已安装descriptor及其引用资料。',
            limitation='产品锁仅证明版本身份，不证明当前服务可用、输入有效或任何数值能力。'),
        can_continue=['读取用户当前附件，检查其字段、单位和缺失信息；本地检查不等于求解器校验。',
                      '使用已可用的独立几何、网格及项目脚本工具继续建模或检查。'],
        must_not=['不得将旧交付包、旧修订profile、历史模型或既有结果当作当前求解器能力或当前任务结果。',
                  '没有当前能力依据时，不推定参数支持、步长规则或可计算性；通用理论估算须明确假设和未校验状态。',
                  '没有新的服务状态或诊断证据时，不反复探测或扩大到旧安装包查找来补足当前能力。'],
        recovery=dict(
            service_mode='external' if external else 'studio_managed',
            instruction=('当前配置为外接服务，Studio不会自动启动它；请恢复所配置服务，再重试原检查。'
                         if external else
                         'PartiCraft在启动及新对话连接时会尝试启动受管计算服务；若软件尚在启动，请就绪后重试。'
                         '持续不可用时请用户保存工作并正常重启PartiCraft，检查计算服务诊断日志。'),
            retry_condition='当前服务恢复连接且身份匹配后可重试原检查；后续工具调用会重新连接，不锁死失败状态。',
            automatic_retry_scheduled=False,
            submission='检查重试不授权新计算；提交响应不明时保留原validation与幂等键核对，不能另建重复作业。'))
    err_code = getattr(error, 'code', None)
    cuda_related_err = (
        err_code in {
            'CUDA_RUNTIME_MISSING',
            'CUDA_GPU_UNSUPPORTED',
            'CUDA_DRIVER_OUTDATED',
            'CUDA_DRIVER_UNAVAILABLE',
            'DEPENDENCY_MISSING',
        }
        or details.get('error_code') in {
            'cuda_runtime_missing',
            'cuda_gpu_unsupported',
            'cuda_driver_outdated',
            'cuda_driver_unavailable',
        }
        or looks_like_cuda_runtime_missing_text(str(error))
    )
    if external and cuda_related_err:
        if err_code == 'CUDA_RUNTIME_MISSING':
            base_context['code'] = 'REMOTE_SOLVER_DEPENDENCY_MISSING'
        base_context['requires_user_confirmation'] = False
        base_context['nvidia_gpu_detected'] = False
        return base_context
    if (
        not external
        and local_diag is not None
        and local_diag.get('status') in ('unsupported', 'driver-outdated', 'driver-unavailable')
        and cuda_related_err
    ):
        hw_payload = build_cuda_unavailable_hardware_payload(
            local_diag,
            upstream_reason=str(raw_reason),
        )
        base_context.update(
            status=hw_payload['status'],
            code=hw_payload['code'],
            error_code=hw_payload['error_code'],
            cuda_status=hw_payload['cuda_status'],
            nvidia_gpu_detected=False,
            requires_user_confirmation=False,
            restart_required=False,
            retryable=False,
            summary=hw_payload['summary'],
            error=hw_payload['message'],
        )
    return base_context

def tool_definitions(existing):
    """Keep common tool names usable without advertising legacy input rules."""
    descriptions = {
        'get_solver_capabilities': '读取所选求解器的精确身份、完整能力、参数规则入口和实际限制。能力说明必须来自当前服务或与当前安装锁匹配的descriptor及其引用资料，不能用旧交付包替代。不可用时回执提供锁定身份及恢复条件；几何与离散工具独立于求解服务。',
        'get_material_schema': '读取当前求解器发布的材料与完整参数目录，返回本地文件和摘要。能力说明必须来自当前服务或与当前安装锁匹配的descriptor引用资料；旧版本资料不能替代。get_solver_profile支持JSON pointer片段与完整规则。',
        'create_model': '按当前求解器发布的profile校验完整原生YAML，保留全部上游字段。返回validation及输入文件，不自动提交求解或创建替代几何。',
        'run_simulation': '按当前求解器公开profile校验并提交完整原生YAML，返回真实作业及状态。此工具包含求解提交。',
        'submit_job': '提交当前所选软件的有效validation，返回作业引用和真实状态。title为业务作业名称；网络重试沿用原validation与幂等键。',
        'get_job_status': '查询当前对话已登记作业的真实状态；current指向本对话当前作业。成功、失败、取消与中断分别返回。',
        'get_results': '读取公开结果清单、可用字段、样本和资产。get_solver_results提供完整结果索引；show_solver_result支持原生视口显示。',
        'download_result': '将结果清单中的资产保存到当前对话results/，完整字节校验后返回本地路径。filename接受资产ID或唯一文件名。',
    }
    result = []
    seen = set()
    for name, description, contract in existing:
        if name in seen:
            continue
        seen.add(name)
        if name in {'create_model', 'run_simulation'}:
            contract = schema(dict(input_yaml=dict(type='string', description='按当前发布profile填写的完整原生YAML；所有已支持字段可用，不按旧版窄枚举限制。'),
                                   title=dict(type='string'), filename=dict(type='string', description='可选项目 inputs/ 下的原始 YAML 文件名；中文和空格可用，同名不同内容保留旧文件并另存版本。'),
                                   analysis_id=dict(type='string'),
                                   assumptions=dict(type='array', items=dict(type='string'))), ['input_yaml'])
        if name == 'get_results':
            _, descriptions[name], contract = next(t for t in TOOLS if t[0] == 'get_solver_results')
        if name == 'plot_result_curve':
            description = '从真实 CSV/TSV/NPZ/JSON 结果绘制曲线至 reports/（自动处理中文字体与负号）。'
            contract = {**contract, 'properties': {**contract['properties'], 'source': dict(type='string',
                description='results/ 下或下载回执路径。')}}
        if name in {'submit_job', 'run_simulation'}:
            contract = {**contract, 'properties': {**contract['properties'],
                'follow_up': dict(type='string', minLength=1, maxLength=6000,
                    description='仅登记用户已授权的后处理及原约束；提交后先交付作业入口，终态后后台在原会话续办。')}}
            descriptions[name] += ' 可用follow_up持久登记已授权后处理，终态自动续办；无需循环查询。'
        if name == 'submit_job':
            contract['properties']['allow_previous_validated'] = dict(type='boolean', default=False)
        result.append((name, descriptions.get(name, description), contract))
    return result + TOOLS


def _record(root):
    return root / '.solver-integration' / 'state.json'


def _load(root):
    path = _record(root)
    try:
        return read_json_resilient(path, strict=True)
    except FileNotFoundError:
        return {}


def _save(root, state):
    atomic_json(_record(root), state)


def _client(root):
    state = _load(root)
    if preprocessing_only():
        return ReferenceClient(root), state
    client = SolverIntegrationClient(os.environ.get('SOLVER_API_URL', 'http://127.0.0.1:18788'),
                                     os.environ.get('SOLVER_API_KEY', ''), state.get('workspace_id'), validation_timeout=600)
    if not client.workspace_id:
        workspace = client.register_workspace(root, display_name=root.name)
        state['workspace_id'] = workspace['workspace_id']
        _save(root, state)
    return client, state


def _descriptor(client):
    protocol = client.protocol()
    if str(protocol.get('protocol_version', protocol.get('version', ''))).split('.')[0] != '1':
        raise ValueError('默认求解器未提供受支持的公共协议，请检查安装。')
    values = client.solvers()['solvers']
    configured_solid = os.environ.get('PARTICRAFT_SOLID_BUILD')
    if configured_solid:
        selected = {'id': 'mpm.implicit.solid', 'version': '1.0.0', 'build': configured_solid}
        found = next((descriptor for descriptor in values if descriptor.get('solver') == selected), None)
        if found is None:
            raise ValueError('运行中的隐式固体求解器与本机启动时锁定的构建不一致。')
        return found, protocol
    only_unified = (
        bool(os.environ.get('TIANIX_SOLVER_URL') or os.environ.get('SOLVER_API_URL'))
        and len(values) == 1
        and values[0].get('solver', {}).get('id') == UNIFIED_SOLVER_ID
    )
    if (
        os.environ.get('PARTICRAFT_UNIFIED_SOLVER') == '1'
        or os.environ.get('PARTICRAFT_LOCAL_SOLVER') == UNIFIED_SOLVER_ID
        or only_unified
    ):
        configured_build = os.environ.get('PARTICRAFT_UNIFIED_BUILD')
        found = next(
            (
                descriptor
                for descriptor in values
                if descriptor.get('solver', {}).get('id') == UNIFIED_SOLVER_ID
                and (not configured_build or descriptor.get('solver', {}).get('build') == configured_build)
            ),
            None,
        )
        if found is None:
            raise ValueError('运行中的统一隐式流固耦合求解器与本机配置不一致，请检查启动状态。')
        return found, protocol
    target_id = PINNED_SOLVER.get('id') or SOLVER_ID
    found = next((d for d in values if d.get('solver', {}).get('id') == target_id), None)
    if found is None:
        raise ValueError('未发现已安装的新默认求解器，未退回旧引擎。')
    if found['solver'] != PINNED_SOLVER:
        raise ValueError('正在运行的求解服务与当前安装锁指定的求解器版本不一致（安装后尚未重启软件），未提交计算。'
                         '请告知用户重启 PartiCraft 以加载新版本；不要修改安装锁或自行启动服务。')
    return found, protocol


def _profile(descriptor):
    values = descriptor['input_profiles']
    if descriptor.get('solver', {}).get('id') == UNIFIED_SOLVER_ID:
        return next((p for p in values if p['id'] == 'mpm.unified.case'), values[0])
    return next((p for p in values if p['id'] == 'mpm.explicit'), values[0])


DISCOVERY_RULES = dict(native_schema='native_parameter_schema', native_catalog='native_parameter_catalog',
                       capabilities='capability_catalog', operations='operation_catalog', result_formats='result_formats')


def _rule(root, client, descriptor, kind):
    if kind in ('schema', 'catalog'):
        profile = _profile(descriptor)
        ref = (profile.get('parameter_catalog') if kind == 'catalog' else None) or profile['schema']
    elif kind in DISCOVERY_RULES:
        ref = descriptor.get('discovery', {}).get(DISCOVERY_RULES[kind])
        if not ref:
            raise ValueError('当前求解器未发布该类发现文档，请读取其能力描述。')
    else:
        raise ValueError('未知求解器规则类别，请使用工具说明中列出的文档类型。')
    path = root / '.solver-integration' / f'{kind}-{ref["sha256"]}.json'
    with path_lock(path):
        if path.is_file():
            try:
                cached = path.read_bytes()
            except OSError:
                cached = b''
            if cached and hashlib.sha256(cached).hexdigest() == ref['sha256']:
                return json.loads(cached), path, ref
        raw = client.artifact_content(ref['artifact_id'])
        if hashlib.sha256(raw).hexdigest() != ref['sha256']:
            raise ValueError('求解器参数规则摘要不匹配，未继续使用。')
        value = json.loads(raw)
        atomic_bytes(path, raw)
        return value, path, ref


def _pointer(value, pointer):
    if pointer == '':
        return value
    if not pointer.startswith('/'):
        raise ValueError('参数路径应使用标准JSON pointer。')
    traversed = ''
    for item in pointer[1:].split('/'):
        item = item.replace('~1', '/').replace('~0', '~')
        if isinstance(value, list):
            try:
                value = value[int(item)]
            except (ValueError, IndexError) as exc:
                raise ValueError(f'JSON pointer {pointer!r} 索引越界或无效（在 {traversed or "/"} 处，列表长度为 {len(value)}）。') from exc
        elif isinstance(value, dict):
            if item not in value:
                keys = ', '.join(sorted(map(str, value.keys()))[:12])
                hint = f'；如查询 JSON Schema 参数块，请尝试 "/properties/{item}" 或 "/$defs/{item}"' if 'properties' in value else ''
                raise ValueError(f'JSON pointer {pointer!r} 未找到键 {item!r}（当前层可用键：{keys}{hint}）。')
            value = value[item]
        else:
            raise ValueError(f'JSON pointer {pointer!r} 无法继续索引标量值（在 {traversed or "/"} 处）。')
        traversed += '/' + item
    return value


def _input_file(root, value):
    candidate = Path(str(value)).expanduser()
    path = contained(root, str(candidate))
    if not path.is_file():
        raise ValueError('当前对话中找不到该输入资产。')
    return path


def _job(state, args):
    key = args.get('job_id', 'current')
    if key == 'current':
        key = state.get('job_id')
    if not key:
        raise ValueError('当前对话还没有本版本的真实作业，请先校验并提交。')
    if key not in state.get('jobs', {}):
        raise ValueError('该作业不属于当前对话的已登记新求解任务。')
    return key


def _authority(root, **values):
    # Studio alone owns workflow revision/decisions. Update only the solver's
    # compatibility receipt, which Studio reads without surrendering its state.
    path = root / '.solver-api' / 'workspace.json'
    with path_lock(path):
        try:
            value = read_json_resilient(path, strict=True)
        except FileNotFoundError:
            value = {}
        value.update(values)
        value['solver_protocol'] = 'tianix-solver-integration/1.0.0'
        value['revision'] = uuid4().hex
        value['updatedAt'] = time.time()
        atomic_json(path, value)


def _save_source_input(root, filename, source):
    """Keep editable source bytes separate from the immutable JSON envelope."""
    is_reserved = getattr(os.path, 'isreserved', None)
    if (not isinstance(filename, str) or not filename or Path(filename).name != filename
            or any(character in filename for character in '/\\:<>"|?*')
            or any(ord(character) < 32 for character in filename)
            or filename.endswith(('.', ' '))
            or (is_reserved(filename) if is_reserved else PureWindowsPath(filename).is_reserved())
            or filename in {'.', '..'}):
        raise ValueError('原始输入请使用当前项目 inputs/ 下的单个文件名。')
    if not isinstance(source, str):
        raise ValueError('原始输入必须是完整 YAML 文本。')
    folder = contained(root, 'inputs')
    folder.mkdir(parents=True, exist_ok=True)
    target = contained(folder, filename)
    content = source.encode('utf8')
    version = 1
    while True:
        candidate = target if version == 1 else contained(folder, f'{target.stem}-{version}{target.suffix}')
        reused = candidate.is_file() and candidate.read_bytes() == content
        if not reused:
            try:
                with candidate.open('xb') as output:
                    output.write(content)
            except FileExistsError:
                version += 1
                continue
        return dict(source_input_path=str(candidate), source_input_sha256=hashlib.sha256(content).hexdigest(),
                    source_input_requested_filename=filename, source_input_version=version,
                    source_input_reused=reused)


def _input_preview(root, parameters, validation_id, input_path, *, solver_id=None, show=True, grid_axes=None, layers=None, document_assets=None, draft_source=None):
    """Build the exact preview on demand, optionally displaying it."""
    if isinstance(parameters, dict) and (issue := _axes_error(parameters.get('grid'))):
        return issue
    try:
        from . import discretization, input_preview, native_geometry
        state_for_assets = _load(root)
        record_for_assets = state_for_assets.get('validations', {}).get(validation_id) or {}
        doc_assets = document_assets
        if doc_assets is None:
            doc_assets = (record_for_assets.get('frozen_input') or {}).get('assets')
        built = input_preview.build(root, parameters, validation_id=validation_id, input_path=str(input_path),
                                    solver_id=solver_id, grid_axes=grid_axes,
                                    asset_sources=state_for_assets.get('asset_sources'),
                                    document_assets=doc_assets, cad_diagnostics=(draft_source or {}).get('cad_diagnostics'))
    except Exception as error:  # Preview problems never block a valid solve.
        return dict(ok=False, error='求解输入预览未生成：' + sanitize_public_error_text(str(error)))
    if built is None:
        return dict(ok=False, error='当前求解器适配器未生成离散预览清单；统一求解器支持 octree/orthogonal/uniform 预览。')
    path, manifest = built
    value = dict(ok=True, manifest_path=str(path), manifest_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                 rigid_count=len(manifest.get('rigids') or []),
                 cells=manifest['grid']['cell_count'],
                 particles=(manifest.get('particles') or {}).get('count', 0),
                 particles_omitted=manifest['source'].get('particles_omitted', False))
    if manifest.get('warnings'):
        value['preview_warnings'] = manifest['warnings']
    phase_sets = (manifest.get('particles') or {}).get('phase_sets')
    if phase_sets:
        value['phase_counts'] = {item['phase']: item['count'] for item in phase_sets}
    if manifest['source'].get('omitted_phases'):
        value['omitted_phases'] = manifest['source']['omitted_phases']
    if manifest.get('boundary_ports'):
        value['boundary_ports'] = manifest['boundary_ports']
    from .full_results import UNIFIED_SOLVER
    try:
        if show and (solver_id in ('mpm.implicit.solid', UNIFIED_SOLVER) or native_geometry.task_result(root).get('document')):
            req_layers = dict(layers) if isinstance(layers, dict) and layers else dict(
                geometry=True, grid=True, particles=bool(manifest.get('particles'))
            )
            if draft_source:
                from particraft_cad.preprocess import _preview, SOLVER_INPUT_DOCUMENT_ID
                if value['particles_omitted'] or value['rigid_count'] != len(parameters.get('rigids') or []):
                    raise ValueError('草案粒子或刚体未完整生成，请检查预算与资产。')
                # Exercise the same reader as the viewport before replacing its selection.
                check = _preview(root, dict(document_id=SOLVER_INPUT_DOCUMENT_ID, manifest_path=str(path),
                                            max_points=50_000))['preview']
                if (check['total_particles'] != value['particles'] or check['cell_count'] != value['cells']
                        or len(check.get('rigids_meta', [])) != value['rigid_count']):
                    raise ValueError('草案预览回读数量不一致。')
                value.update(sampled_particles=len(check['particles_mm']), sample_limit=50_000)
                _, current = _resolve_active_cad_document(root, draft_source['document_id'], None)
                if current != draft_source['revision']:
                    raise ValueError('CAD 修订已变化，请重新组装后预览。')
            shown = discretization.show(root, dict(manifest_path=str(path), layers=req_layers), layers=req_layers)
            value['displayed'] = bool(shown.get('ok'))
            if shown.get('view_request'):
                value['view_request'] = shown['view_request']
            if not shown.get('ok'):
                value['display_error'] = shown.get('error') or shown.get('summary')
    except Exception as error:
        value['display_error'] = sanitize_public_error_text(str(error))
    return value


PROGRAM_TIME_STEP_KEYS = ('dt', 'cfl')


def _program_time_step(parameters):
    """The solver chooses dt from its own CFL estimate; requested values are removed.

    Returns a copy without solver.dt/solver.cfl and the removed values, so the
    receipt can tell the Agent what was ignored instead of silently changing it.
    """
    solver = parameters.get('solver')
    if not isinstance(solver, dict):
        return parameters, {}
    removed = {key: solver[key] for key in PROGRAM_TIME_STEP_KEYS if key in solver}
    if not removed:
        return parameters, {}
    return {**parameters, 'solver': {k: v for k, v in solver.items() if k not in removed}}, removed


# Throughput defaults applied only when the input leaves them unset. Neither
# changes the solution: history is diagnostic sampling, and checking PCG
# convergence less often can only add iterations under the same tolerance.
PERFORMANCE_DEFAULTS = (('output', 'history_stride', 10), ('pressure', 'convergence_check_interval', 5))


def _performance_defaults(parameters):
    applied = {}
    if not isinstance(parameters.get('grid'), dict):
        return parameters, applied  # Only complete case inputs get defaults.
    result = dict(parameters)
    for section, key, value in PERFORMANCE_DEFAULTS:
        current = result.get(section)
        if section in result and not isinstance(current, dict):
            continue
        if key in (current or {}):
            continue
        result[section] = {**(current or {}), key: value}
        applied[section + '.' + key] = value
    output = result.get('output')
    if isinstance(output, dict):
        output = dict(output)
        defaults = dict(solid_output_fields=['displacement', 'velocity', 'stress', 'strain', 'plastic_strain'],
                        water_output_fields=['displacement', 'velocity', 'pressure'])
        if output.get('solid_output_fields', True) is None or output.get('water_output_fields', True) is None:
            defaults.update(solid_output_fields=None, water_output_fields=None)
        # An explicit step cadence (or frame_count=None) remains authoritative.
        solver = result.get('solver')
        if not isinstance(solver, dict) or 'output_stride' not in solver:
            defaults['frame_count'] = 50
        for key, value in defaults.items():
            if key not in output:
                output[key] = value
                applied['output.' + key] = value
        result['output'] = output
    if 'boundary' not in result:
        water = result.get('water')
        outlets = water.get('outlet_planes', []) if isinstance(water, dict) else []
        if isinstance(outlets, str): outlets = [outlets]
        if isinstance(outlets, list):
            outlets = {str(plane).strip().lower() for plane in outlets}
            planes = [dict(plane=axis + side, axes=[axis]) for axis in 'xyz'
                      for side in ('min', 'max') if axis + side not in outlets]
            result['boundary'] = dict(fixed_planes=planes)
            applied['boundary.fixed_planes'] = planes
    return result, applied


def _snapshot_override_warning(parameters):
    output = parameters.get('output')
    if not isinstance(output, dict):
        return None
    cadence = next((key for key in ('frame_count', 'time_interval') if key in output), None)
    times = parameters
    for key in ('advanced', 'coupled', 'observations', 'snapshot_times_s'):
        times = times.get(key) if isinstance(times, dict) else None
    if not cadence or not isinstance(times, list):
        return None
    effect = '[] 禁用快照，计划输出 0 帧。' if not times else '快照按显式时间表输出。'
    return dict(code='SNAPSHOT_SCHEDULE_OVERRIDE', severity='warning',
                pointer='/document/parameters/advanced/coupled/observations/snapshot_times_s',
                message=f'advanced.coupled.observations.snapshot_times_s 优先于 output.{cadence}。'
                        f'{effect}如需按 output.{cadence} 输出，请移除 snapshot_times_s 键。')


_UDF_PUBLIC_SDK_NAMES = frozenset({'unified_mpm_sdk', 'particraft_udf_sdk'})


def _iter_udf_mount_specs(parameters: object) -> list[tuple[str, dict]]:
    """Collect all Tier-2 UDF mount specs across the 5 canonical UnifiedCase hooks."""
    if not isinstance(parameters, dict):
        return []
    found: list[tuple[str, dict]] = []
    mpm = parameters.get('mpm')
    if isinstance(mpm, dict):
        mat = mpm.get('material')
        if isinstance(mat, dict) and isinstance(mat.get('custom'), dict):
            found.append(('/mpm/material/custom', mat['custom']))
        regions = mpm.get('regions')
        if isinstance(regions, list):
            for idx, reg in enumerate(regions):
                if isinstance(reg, dict):
                    rmat = reg.get('material')
                    if isinstance(rmat, dict) and isinstance(rmat.get('custom'), dict):
                        found.append((f'/mpm/regions/{idx}/material/custom', rmat['custom']))
    fluid = parameters.get('fluid')
    if isinstance(fluid, dict):
        fmat = fluid.get('material')
        if isinstance(fmat, dict) and isinstance(fmat.get('custom'), dict):
            found.append(('/fluid/material/custom', fmat['custom']))
    coupling = parameters.get('coupling')
    if isinstance(coupling, dict) and isinstance(coupling.get('custom'), dict):
        found.append(('/coupling/custom', coupling['custom']))
    rigids = parameters.get('rigids')
    if isinstance(rigids, list):
        for idx, rigid in enumerate(rigids):
            if isinstance(rigid, dict):
                mot = rigid.get('motion')
                if isinstance(mot, dict):
                    if isinstance(mot.get('controller'), dict):
                        found.append((f'/rigids/{idx}/motion/controller', mot['controller']))
                        if mot.get('kind') in (None, 'controller') and any(
                            isinstance(mot.get(k), str) and mot[k].strip() for k in ('file', 'target')
                        ):
                            found.append((f'/rigids/{idx}/motion', mot))
                    elif mot.get('kind') == 'controller' and any(
                        k in mot for k in ('file', 'target', 'module', 'id', 'plugin_id')
                    ):
                        found.append((f'/rigids/{idx}/motion', mot))
    return found


def _check_udf_single_file_self_contained(py_path: Path, pointer: str) -> None:
    """Reject relative or local-sibling multi-file imports before uploading a UDF script."""
    try:
        source = py_path.read_text(encoding='utf-8-sig')
    except OSError as exc:
        raise ValueError(f'无法读取 UDF 脚本文件 {py_path.name}（位置 {pointer}）：{exc}') from exc
    try:
        tree = ast.parse(source, filename=str(py_path))
    except SyntaxError as exc:
        raise ValueError(
            f'UDF 脚本 {py_path.name} 存在语法错误（位置 {pointer} 第 {exc.lineno} 行）：{exc.msg}'
        ) from exc

    parent = py_path.parent
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                dots = '.' * node.level
                mod = node.module or ''
                raise ValueError(
                    f'UDF 脚本 {py_path.name} 使用了相对导入 "from {dots}{mod} import ..."（位置 {pointer} 第 {node.lineno} 行）。'
                    '隔离求解服务仅上传单个自包含 .py 文件，请将本地辅助模块合并为单文件自包含 UDF 脚本后重试。'
                )
            if node.module:
                top = node.module.split('.', 1)[0]
                if top not in _UDF_PUBLIC_SDK_NAMES and (
                    (parent / f'{top}.py').is_file() or (parent / top / '__init__.py').is_file()
                ):
                    raise ValueError(
                        f'UDF 脚本 {py_path.name} 导入了同目录本地模块 "{top}"（位置 {pointer} 第 {node.lineno} 行）。'
                        f'隔离求解服务仅上传单个自包含 .py 文件，请将 "{top}" 合并入单文件自包含 UDF 脚本后重试。'
                    )
        elif isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split('.', 1)[0]
                if top not in _UDF_PUBLIC_SDK_NAMES and (
                    (parent / f'{top}.py').is_file() or (parent / top / '__init__.py').is_file()
                ):
                    raise ValueError(
                        f'UDF 脚本 {py_path.name} 导入了同目录本地模块 "{top}"（位置 {pointer} 第 {node.lineno} 行）。'
                        f'隔离求解服务仅上传单个自包含 .py 文件，请将 "{top}" 合并入单文件自包含 UDF 脚本后重试。'
                    )


def _resolve_and_bind_udf_assets(
    root: Path,
    client,
    state: dict,
    parameters: dict,
    existing_assets: list[dict] | None = None,
) -> tuple[dict, list[dict], list[tuple[str, dict]]]:
    """Scan all 5 Tier-2 UDF mount points, auto-bind asset:<role> or upload workspace .py files.

    Never mutates the caller's ``parameters`` dict or ``existing_assets`` list.
    """
    initial_specs = _iter_udf_mount_specs(parameters)
    bound_assets: list[dict] = []
    bound_by_role: dict[str, dict] = {}
    for item in (existing_assets or []):
        if isinstance(item, dict):
            role = item.get('role')
            if isinstance(role, str) and role:
                if role in bound_by_role:
                    continue
                bound_by_role[role] = dict(item)
                bound_assets.append(bound_by_role[role])
            else:
                bound_assets.append(dict(item))
    if not initial_specs:
        return parameters, bound_assets, []

    params_copy = copy.deepcopy(parameters)
    udf_specs = _iter_udf_mount_specs(params_copy)

    session_by_role: dict[str, dict] = {}
    session_by_sha: dict[str, dict] = {}
    for aid, info in (state.get('asset_sources') or {}).items():
        if not isinstance(info, dict):
            continue
        r = info.get('role')
        sha = info.get('sha256')
        if isinstance(r, str) and r and isinstance(sha, str) and sha:
            ref = {'role': r, 'artifact_id': aid, 'sha256': sha}
            session_by_role[r] = ref
            src_path = str(info.get('path') or '')
            if src_path.lower().endswith('.py') or r.startswith('udf_'):
                session_by_sha[sha] = ref

    resolved_root = Path(root).resolve()
    state_dirty = False

    pending_refs: list[tuple[dict, str, str, Path | None]] = []
    for pointer, spec in udf_specs:
        for ref_key in ('file', 'target'):
            raw_ref = spec.get(ref_key)
            if not isinstance(raw_ref, str) or not raw_ref.strip():
                continue

            ref_str = raw_ref.strip()
            full_ptr = f'{pointer}/{ref_key}'

            if ref_str.startswith('asset:'):
                pending_refs.append((spec, ref_key, ref_str[6:].strip(), None))
                continue

            cand = Path(ref_str).expanduser()
            if not cand.is_absolute():
                cand = resolved_root / cand
            try:
                resolved_path = cand.resolve(strict=False)
            except OSError as exc:
                raise ValueError(f'UDF 文件路径无法解析：{ref_str}（位置 {full_ptr}）') from exc
            if not resolved_path.is_relative_to(resolved_root):
                raise ValueError(
                    f'UDF 文件路径越界，严禁访问当前项目工作区以外的文件：{ref_str}（位置 {full_ptr}）'
                )
            if resolved_path.suffix.lower() != '.py':
                raise ValueError(
                    f'UDF 脚本必须是工作区内的 .py 文件或已注册的 asset:<role>：{ref_str}（位置 {full_ptr}）'
                )
            if not resolved_path.is_file():
                raise ValueError(
                    f'当前项目工作区内找不到 UDF 脚本文件：{ref_str}（位置 {full_ptr}）'
                )

            _check_udf_single_file_self_contained(resolved_path, full_ptr)
            pending_refs.append((spec, ref_key, ref_str, resolved_path))

    for spec, ref_key, ref_token, resolved_path in pending_refs:
        if resolved_path is None:
            role = ref_token
            if not role or role in bound_by_role:
                continue
            if role in session_by_role:
                ref_obj = dict(session_by_role[role])
                bound_assets.append(ref_obj)
                bound_by_role[role] = ref_obj
            continue

        raw_bytes = resolved_path.read_bytes()
        digest = hashlib.sha256(raw_bytes).hexdigest()

        cached = session_by_sha.get(digest)
        if cached is not None and (
            cached['role'] not in bound_by_role or bound_by_role[cached['role']].get('sha256') == digest
        ):
            ref_obj = dict(cached)
        else:
            slug = re.sub(r'[^A-Za-z0-9_.-]', '_', resolved_path.stem).strip('._-') or 'plugin'
            base_role = f'udf_{slug[:40]}_{digest[:8]}'
            role = base_role
            suffix_idx = 2
            while (
                (role in bound_by_role and bound_by_role[role].get('sha256') != digest)
                or (role in session_by_role and session_by_role[role].get('sha256') != digest)
            ):
                role = f'{base_role[:54]}_{suffix_idx}'
                suffix_idx += 1
            uploaded = client.upload_artifact(
                resolved_path,
                name=resolved_path.name,
                role=role,
                media_type='text/x-python',
            )
            aid = uploaded['artifact_id']
            uploaded_sha = uploaded['sha256']
            state.setdefault('assets', {})[aid] = uploaded
            state.setdefault('asset_sources', {})[aid] = dict(
                path=str(resolved_path), sha256=uploaded_sha, role=role
            )
            state_dirty = True
            ref_obj = {'role': role, 'artifact_id': aid, 'sha256': uploaded_sha}
            session_by_role[role] = ref_obj
            session_by_sha[digest] = ref_obj

        if ref_obj['role'] not in bound_by_role:
            bound_assets.append(ref_obj)
            bound_by_role[ref_obj['role']] = ref_obj
        spec[ref_key] = f"asset:{ref_obj['role']}"

    if state_dirty:
        _save(root, state)
        engineering.reconcile(root)

    return params_copy, bound_assets, udf_specs


def _run_udf_selftest(client, parameters: dict, assets: list[dict]) -> tuple[bool, dict | None, list[dict]]:
    """Invoke REST POST /solver/v1/udf-selftests for cases containing Tier-2 UDF plugins."""
    payload: dict = {'case': parameters, 'assets': assets}
    ws_id = getattr(client, 'workspace_id', '')
    if ws_id:
        payload['workspace_id'] = ws_id

    try:
        if hasattr(client, 'udf_selftest'):
            raw = client.udf_selftest(payload)
        elif hasattr(client, 'call'):
            raw = client.call('POST', '/solver/v1/udf-selftests', payload)
        else:
            return True, None, []
    except SolverIntegrationError as exc:
        if exc.status == 404:
            return True, {'status': 'unavailable', 'skipped': True, 'reason': 'endpoint_not_supported'}, []
        clean_payload = sanitize_public_error_payload(exc.payload)
        err_obj = clean_payload.get('error') if isinstance(clean_payload.get('error'), dict) else clean_payload
        err_code = str(err_obj.get('code') or exc.code or 'UDF_SELFTEST_FAILED')
        err_msg = str(err_obj.get('message') or sanitize_public_error_text(str(exc)) or 'UDF selftest failed.')
        err_issue: dict = {'code': err_code, 'severity': 'error', 'message': err_msg}
        details = err_obj.get('details')
        if isinstance(details, dict) and isinstance(details.get('pointer'), str):
            err_issue['pointer'] = details['pointer']
        if isinstance(err_obj.get('hint'), str) and err_obj['hint']:
            err_issue['hint'] = err_obj['hint']
        report = {
            'ok': False,
            'status': 'failed',
            'http_status': exc.status,
            'issues': [err_issue],
            'error': clean_payload,
        }
        return False, report, [err_issue]

    report = sanitize_public_error_payload(raw) if isinstance(raw, dict) else {'ok': False, 'status': 'failed', 'issues': []}
    ok = bool(report.get('ok', report.get('status') == 'passed'))
    issues = [iss for iss in (report.get('issues') or []) if isinstance(iss, dict)]
    if not ok and not issues:
        issues = [{
            'code': 'UDF_SELFTEST_FAILED',
            'severity': 'error',
            'message': 'UDF 插件自检未通过（切线刚度/客观性/插件契约校验失败）。',
        }]
    return ok, report, ([] if ok else issues)


def _compose_digest(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(data.encode('utf-8')).hexdigest()


def _check_draft_assets(root, state, parameters, assets):
    """Detect known CAD substitutions only. Independent imports have no CAD authority."""
    if not isinstance(assets, list) or not assets or not state.get('cad_drafts'):
        return
    digest = _compose_digest(parameters)
    generated = set()
    matches = []
    candidates = []
    for filename, draft in state['cad_drafts'].items():
        if not isinstance(draft, dict) or draft.get('directory') != str(root.resolve()):
            continue
        refs = draft.get('assets', [])
        generated.update(draft.get('generated_ids', [a['artifact_id'] for a in refs if isinstance(a, dict)
                                                     and 'artifact_id' in a]))
        if draft.get('parameters_sha256', digest) != digest:
            continue
        try:
            path = contained(root, filename)
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != draft['input_sha256']:
                continue
            payload = json.loads(raw)
            if payload['assets'] == refs and _compose_digest(payload['parameters']) == digest:
                if refs == assets and all(draft.get(k) == v for k, v in _draft_workspace(root, state).items()):
                    matches.append(draft.get('cad_diagnostics'))
                candidates.append({(a['role'], a['sha256']) for a in refs})
        except (OSError, ValueError, KeyError, TypeError):
            continue
    # An identical re-export of an unchanged part can have a new artifact ID.
    known = {(a.get('role'), a.get('sha256')) for a in assets
             if isinstance(a, dict) and a.get('artifact_id') in generated}
    if known and candidates and not any(known <= allowed for allowed in candidates):
        raise ValueError('CAD_ASSET_MISMATCH：参数与已组装的 CAD 资产不一致，请使用同一草案的资产或重新组装。')
    # A bare validation may inherit only an exact, unambiguous draft from this session.
    if matches and all(item == matches[0] for item in matches):
        return matches[0]


def _cad_revisions(root):
    # SDK publications can bypass MCP. Compare document heads, never display selections or exports.
    if not (root / '.particraft/cad/workspace-v1.json').is_file():
        return {}
    from particraft_cad.storage import locked_state
    with locked_state(root) as (_, cad):
        return {key: doc['head'] for key, doc in cad['documents'].items()}


def mark_validation_stale(root, tool, *, failure=None, document=None, parameter=None):
    """Keep edits on frozen records in this conversation, even when 'current' was cleared."""
    reason = dict(tool=tool)
    if failure is not None:
        reason['reason'] = 'edit_failed'
        if isinstance(failure, dict):
            for key in ('code', 'status', 'summary'):
                value = failure.get(key)
                if isinstance(value, str):
                    reason[key] = sanitize_public_error_text(value, max_chars=240)
            issues = failure.get('issues')
            if isinstance(issues, list) and issues and isinstance(issues[0], dict):
                for key in ('path', 'pointer', 'message'):
                    value = issues[0].get(key)
                    if isinstance(value, str):
                        reason[key] = sanitize_public_error_text(value, max_chars=240)
        else:
            reason.update(code=type(failure).__name__, summary=sanitize_public_error_text(str(failure), max_chars=240))
    else:
        reason.update(reason='geometry_changed', document_id=document.get('id'), revision=document.get('revision'))
        if isinstance(parameter, str):
            reason['parameter'] = sanitize_public_error_text(parameter, max_chars=96)
    with path_lock(_record(root)):
        state = _load(root)
        changed = False
        for record in state.get('validations', {}).values():
            if document and type(document.get('revision')) is int:
                # A replay of an already committed operation is not a new geometry edit.
                known = record.get('cad_revisions', {}).get(document.get('id'))
                if known is not None and known >= document['revision']:
                    continue
            reasons = record.setdefault('validation_stale_reason', [])
            if not reasons or reasons[-1] != reason:
                reasons.append(reason)
                changed = True
        if changed:
            _save(root, state)


def stale_validation_error(root, state, args):
    identity = args.get('validation_id', 'current')
    if identity == 'current':
        identity = state.get('validation_id')
    record = state.get('validations', {}).get(identity, {})
    if args.get('allow_previous_validated') is True:
        return None
    reasons = list(record.get('validation_stale_reason', []))
    if 'cad_revisions' in record:
        previous = record['cad_revisions']
        current = _cad_revisions(root)
        for doc_id in sorted(previous.keys() | current.keys()):
            revision = current.get(doc_id)
            if previous.get(doc_id) != revision and not any(
                    r.get('document_id') == doc_id and r.get('revision') == revision for r in reasons):
                reasons.append(dict(reason='geometry_changed', document_id=doc_id, revision=revision))
    if not reasons:
        return None
    return dict(ok=False, status='stale_validation', code='STALE_VALIDATION_AFTER_UNAPPLIED_EDIT',
                validation_id=identity, validation_stale_reason=reasons, submitted=False,
                summary='此校验之后有未生效的改参或几何变更，旧输入未提交。',
                next_step='请修复并重新 validate_solver_input、compose_solver_case 或 import_solver_case。'
                          '如明确重跑旧输入，可传 allow_previous_validated=true。')


def _clear_current_validation(root, state):
    state.pop('validation_id', None)
    state.pop('idempotency_key', None)
    _save(root, state)
    _authority(root, validation_id=None)


def _draft_workspace(root, state):
    return dict(directory=str(root.resolve()), workspace_id=state.get('workspace_id'),
                session_id=os.environ.get('PARTICRAFT_STUDIO_SESSION_ID'))


def _floating_islands(root, client, state, case, assets):
    import numpy as np
    from particraft_cad.preprocess import _published, _publish, _publication_key, _file_sha256
    from particraft_cad.support import particle_cells, support
    from particraft_preprocessing.octree_preview import build_octree_from_unified_spec

    from .input_preview import _rigid_world_meshes

    root = Path(root).resolve()
    tree, pending = None, []
    solid = case['mpm']
    fixed = {id(r.get('initial', r)) for r in solid.get('regions', []) if isinstance(r, dict) and r.get('fixed')}
    files = list(_distribution_files(root, {'mpm': solid}, asset_sources=state.get('asset_sources'), document_assets=assets))
    for field, seed, ref, path in files:
        if (not ref.startswith('asset:') or path.parent.parent != root/'inputs' or path.name != 'initial_particles.npz'
                or not path.parent.name.startswith('cad-assets-') or seed.get('fixed') or id(seed) in fixed):
            continue
        key = json.loads(contained(root, path.with_name('receipt.json')).read_bytes()).get('publication_key')
        source = _published(root, path.parent, path.parent.name.removeprefix('cad-assets-'), key)
        if not source or source.get('role') != 'deformable':
            continue
        with np.load(path) as data:
            xyz = data['positions']
            try:
                if tree is None:
                    grid, warnings = case['grid'], []
                    meshes = _rigid_world_meshes(root, case, warnings, asset_sources=state.get('asset_sources'),
                                                 document_assets=assets, input_path=None) if grid.get('kind') == 'octree' else {}
                    tree, _ = build_octree_from_unified_spec(
                        grid if grid.get('kind') == 'octree' else dict(grid, max_level=0), case,
                        root_dir=root, rigid_meshes=meshes, warnings=warnings)
                cells = particle_cells(tree, xyz)
            except (ValueError, KeyError, TypeError):
                return {}  # Let native validation diagnose invalid grids and out-of-domain seeds.
            names = source.get('solid_names') or [ref[6:]]
            ids = np.load(path.with_name('solid_owners.npy')) if source.get('solid_names') else np.zeros(len(xyz), np.int32)
            info, keep = support(tree, cells, xyz, ids, names, data['volume'], case)
        if keep is not None:
            pending.append((field, seed, ref, path, info, keep, ids, names))

    # Publish only after every region has passed. Never overwrite the original distribution or a shared role.
    reports = []
    for field, seed, ref, path, info, keep, ids, names in pending:
        op = str(uuid4())
        dest = root/'inputs'/f'cad-assets-{op}'
        args = dict(source=path.parent.name, grid=case['grid'], boundary=case.get('boundary'))
        with TemporaryDirectory(dir=root/'inputs') as tmp, np.load(path) as data:
            stage = Path(tmp)/'bundle'
            stage.mkdir()
            out = stage/path.name
            np.savez_compressed(out, **{k: data[k][keep] if k in ('positions','domain_sizes','mass','volume') else data[k]
                                       for k in data.files if k != 'particle_id'}, particle_id=np.arange(keep.sum()))
            np.save(stage/'solid_owners.npy', ids[keep])
            _publish(root, stage, dest, op, _publication_key(args), args, dict(info, role='deformable', solid_names=names,
                     particle_count=int(keep.sum()), asset_path=(dest/path.name).relative_to(root).as_posix(), sha256=_file_sha256(out)))
        role = ref[6:]
        if sum(r == ref for _, _, r, _ in files) > 1:
            role = 'pruned_' + op.replace('-', '')
            seed['file'] = 'asset:' + role
        else:
            assets.remove(next(a for a in assets if a['role'] == role))
        registered = _register_solver_asset(root, client, state, dict(path=str(dest/path.name), role=role))
        assets.append(registered['document_asset'])
        reports.append(dict(info['pruned_floating_islands'], seed=field, asset=registered['document_asset']))
    return {'pruned_floating_islands': reports} if reports else {}


def _validate(root, client, state, args, *, save_source=False, model=None, imported_case=False,
              default_cadence=False, cad_source: dict | None = None, cad_diagnostics=None):
    _clear_current_validation(root, state)
    parameters = args.get('parameters')
    if parameters is None:
        parameters = load_native_yaml(args.get('input_yaml', ''))
    if not isinstance(parameters, dict):
        raise ValueError('求解输入必须是完整参数对象。')
    if issue := _axes_error(parameters.get('grid')):
        return issue
    descriptor = None if preprocessing_only() else _descriptor(client)[0]
    if not preprocessing_only() and not imported_case and cad_source is None:
        cad_diagnostics = _check_draft_assets(root, state, parameters, args.get('assets'))
    pruning = {}
    if isinstance(parameters.get('mpm'), dict) and args.get('assets') and parameters.get('grid'):
        from particraft_cad.errors import CadError
        try:
            candidate, assets = copy.deepcopy(parameters), list(args['assets'])
            pruning = _floating_islands(root, client, state, candidate, assets)
            if pruning:
                parameters, args = candidate, dict(args, parameters=candidate, assets=assets)
        except CadError as exc:
            code = exc.code.upper()
            return dict(ok=False, status='invalid', code=code, error_code=code, summary=str(exc), **(exc.details or {}),
                        issues=[dict(code=code, severity='error', message=str(exc), **(exc.details or {}))])
    if preprocessing_only():
        from .prepared_input import prepare
        return {**prepare(root, client, state, args, save_source=save_source, default_cadence=default_cadence), **pruning}
    source_input = (_save_source_input(root, args['filename'], args.get('input_yaml'))
                    if save_source and 'filename' in args else {})
    profile = _profile(descriptor)
    cad_revisions = _cad_revisions(root)
    ignored_time_step, performance_defaults = [], {}
    native_cfl = descriptor["solver"]["id"] == "mpm.partitioned.solid-water"
    if native_cfl and not imported_case:
        parameters, ignored_time_step = _program_time_step(parameters)
        parameters, performance_defaults = _performance_defaults(parameters)
    analysis_id = args.get('analysis_id')
    if analysis_id:
        # Resolve metadata before remote validation. It never changes the
        # upstream document or restricts supported solver parameters.
        analysis_id = engineering._identifier(analysis_id)
        if not engineering._read(engineering._base(root) / 'analyses' / (analysis_id + '.json')):
            raise ValueError('找不到所引用的分析，请先登记真实来源。')
    document = model['document'] if model else None
    references = []
    automatic_analysis = False
    if model:
        available = model['sources']
        if descriptor['solver']['id'] == 'mpm.implicit.solid':
            initial = (parameters.get('mpm') or {}).get('initial') or {}
            if initial.get('kind') == 'box' and isinstance(initial.get('bounds_m'), (list, tuple)):
                bounds = initial['bounds_m']
                docs = (document.get('document') or document).get('documents', [])
                selected = {(item['document'], name) for item in available for name in item['objects']}
                boxes = [item['bbox_min'] + item['bbox_max'] for doc in docs for item in doc.get('features', [])
                         if (doc['name'], item.get('name')) in selected and item.get('type') == 'Part::Box'
                         and item.get('bbox_min') and item.get('bbox_max')]
                if len(bounds) == 6 and all(type(v) in (int, float) for v in bounds) and len(boxes) == len(selected) and not any(all(math.isclose(value / 1000, expected, abs_tol=1e-8)
                                                      for value, expected in zip(box, bounds)) for box in boxes):
                    return dict(ok=False, status='model_input_mismatch',
                        summary='初始材料域与工程树中已保存的长方体尺寸或位置不一致。请按本算例的材料域建模或修正输入。')
        if analysis_id:
            plan = engineering._read(engineering._base(root) / 'analyses' / (analysis_id + '.json'))
            references = plan.get('geometry') or []
            current = engineering._current_source_references(root, references, document)
            names = {(entry['document'], name) for entry in available for name in entry['objects']}
            if not current or any((item['document'], name) not in names for item in current for name in item['objects']):
                raise ValueError('分析需要绑定当前已保存的实体或网格模型。请核对工程树中的来源，再重新登记分析。')
        else:
            automatic_analysis = True
            references = [dict(document=item['document'], objects=item['objects']) for item in available]
            model_key = engineering._digest(sorted(item['path'] for item in available))[:24]
            analysis_id = 'model-' + model_key
    parameters, bound_assets, udf_specs = _resolve_and_bind_udf_assets(
        root, client, state, parameters, args.get('assets', [])
    )
    envelope = dict(protocol_version='1.0.0', workspace_id=client.workspace_id,
                    solver={**descriptor['solver'], 'descriptor_revision': descriptor['revision']},
                    operation_id=args.get('operation_id', 'solve'),
                    profile=dict(id=profile['id'], version=profile['version'], schema_sha256=profile['schema']['sha256']),
                    document=dict(parameters=parameters, assets=bound_assets, assumptions=args.get('assumptions', [])),
                    required_features=args.get('required_features', []))
    result = sanitize_public_error_payload(client.validate(envelope))
    request_path = root / 'inputs' / f'solver-input-{uuid4().hex}.json'
    atomic_json(request_path, envelope)
    valid = result.get('status') == 'valid'
    raw_issues = list(result.get('issues')) if isinstance(result.get('issues'), list) else []
    udf_selftest_report = None
    if valid and udf_specs:
        selftest_ok, udf_selftest_report, selftest_issues = _run_udf_selftest(client, parameters, bound_assets)
        if not selftest_ok:
            valid = False
            raw_issues.extend(selftest_issues)
            result = {k: v for k, v in result.items() if k != 'validation_id'}
            result['status'] = 'invalid'
            result['issues'] = raw_issues
        if udf_selftest_report is not None:
            result = {**result, 'udf_selftest': udf_selftest_report}
    upstream_warnings = result.get('warnings')
    if isinstance(upstream_warnings, list):
        validation_warnings = list(upstream_warnings)
        for notice in preview_cache.seed_warnings(result):
            if notice not in validation_warnings:
                validation_warnings.append(notice)
    else:
        validation_warnings = [
            iss for iss in raw_issues
            if isinstance(iss, dict) and iss.get('severity') == 'warning'
        ]
    schedule_warning = None
    if valid and not default_cadence and 'output.frame_count' not in performance_defaults:
        schedule_warning = _snapshot_override_warning(parameters)
        if schedule_warning:
            validation_warnings.append(schedule_warning)
    discretization_diagnostics = result.get('discretization_diagnostics')
    primary_error_code = None
    if not valid:
        if isinstance(result.get('code'), str) and result.get('code'):
            primary_error_code = result['code']
        else:
            for iss in raw_issues:
                if isinstance(iss, dict) and iss.get('severity', 'error') != 'warning' and isinstance(iss.get('code'), str):
                    primary_error_code = iss['code']
                    break
    # Rejected new input invalidates the local "current" alias. It must never
    # cause a subsequent submit to reuse an earlier, different accepted model.
    state.pop('validation_id', None)
    state.pop('idempotency_key', None)
    state['last_validation'] = result
    state['input_path'] = str(request_path)
    state['solver'] = descriptor['solver']
    state['descriptor_revision'] = descriptor['revision']
    state['profile'] = envelope['profile']
    if valid:
        state['validation_id'] = result['validation_id']
        state['title'] = args.get('title') or state.get('title')
        frozen_input = dict(validation_id=result['validation_id'], input_digest=result.get('input_digest'),
            document_sha256=hashlib.sha256(json.dumps(envelope['document'], ensure_ascii=False, sort_keys=True,
                separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest(),
            solver=result.get('solver', envelope['solver']), profile=result.get('profile', envelope['profile']),
            descriptor_revision=descriptor['revision'], assets=envelope['document']['assets'], analysis_id=analysis_id,
            **({'estimate': result['estimate']} if isinstance(result.get('estimate'), dict) else {}),
            effective_parameters=result.get('effective_parameters'), resolved_input=result.get('resolved_input'),
            **({'discretization_diagnostics': discretization_diagnostics} if discretization_diagnostics is not None else {}),
            **({'udf_selftest': udf_selftest_report} if udf_selftest_report is not None else {}),
            **({'warnings': validation_warnings} if validation_warnings else {}))
        if cad_diagnostics:
            frozen_input['cad_diagnostics'] = cad_diagnostics
        resolved_cad_source = None if imported_case else cad_source
        state.setdefault('validations', {})[result['validation_id']] = dict(input_path=str(request_path),
            cad_revisions=cad_revisions,
            source_input_path=source_input.get('source_input_path'),
            solver=descriptor['solver'], analysis_id=analysis_id, frozen_input=frozen_input,
            **({'cad_source': resolved_cad_source} if resolved_cad_source else {}))
        if model:
            native_document = engineering._document(root)
            bound = engineering._current_source_references(root, references, native_document)
            saved = engineering.geometry_sources(root, references, document)
            status, _ = engineering._source_freshness(root, saved, native_document)
            if not bound or status != 'current':
                raise ValueError('模型在校验期间已变化，请保存后重新校验。')
        if automatic_analysis:
            engineering.register_analysis(root, dict(analysis_id=analysis_id,
                label=args.get('title') or '仿真分析', source_geometry=references, parameters=parameters), document)
        engineering.capture_validation(root, result['validation_id'], envelope, analysis_id, document, imported_case=imported_case)
    _authority(root, validation_id=state.get('validation_id'), integration_input=str(request_path),
               integration_workspace=client.workspace_id)
    _save(root, state)
    engineering.reconcile(root)
    saved_parameters = {}
    preview = {}
    if valid:
        for key in ('effective_parameters', 'resolved_input'):
            ref = result.get(key)
            if isinstance(ref, dict) and ref.get('artifact_id'):
                target = root / '.solver-integration' / 'validations' / result['validation_id'] / f'{key}.json'
                client.download_artifact(ref['artifact_id'], target, ref.get('sha256'))
                saved_parameters[key + '_path'] = str(target)
        state['validations'][result['validation_id']].update(saved_parameters)
        _save(root, state)
        try:
            preview = _register_input_view(root, result['validation_id'], descriptor['solver']['id'])
        except Exception as error:
            preview = dict(ok=False, error='输入已校验，求解区域视图暂不可用：' + sanitize_public_error_text(str(error)))
    output_policy = parameters.get('output') if isinstance(parameters.get('output'), dict) else {}
    count = output_policy.get('frame_count')
    schedule = (f'{count} frames including t=0 and t=T; interval T/{count-1}'
                if isinstance(count, int) and not isinstance(count, bool) and count > 1
                else 'Explicit step cadence or native output schedule preserved.')
    modeling_advisories = evaluate_modeling_guardrails(parameters)
    seen_warn_codes = {w.get('code') for w in validation_warnings if isinstance(w, dict) and w.get('code')}
    for adv in modeling_advisories:
        if (
            isinstance(adv, dict)
            and adv.get('severity') == 'warning'
            and adv.get('code') in ('OCTREE_UNBOUNDED_SURFACE_RISK', 'COUPLED_DRY_DENSITY_SANITY')
            and adv.get('code') not in seen_warn_codes
        ):
            validation_warnings.append(dict(adv))
            seen_warn_codes.add(adv.get('code'))
    field_corrections = diagnose_common_parameter_mistakes(parameters) if not valid else []
    npz_issues: list[dict] = []
    if not valid:
        sources = dict(
            asset_sources=state.get('asset_sources'),
            document_assets=envelope['document']['assets'],
            input_path=str(request_path),
        )
        npz_issues, npz_origin_corrections = _diagnose_npz_double_origin_offset(root, parameters, **sources)
        npz_issues.extend(_diagnose_npz_fields(root, parameters, **sources))
        if npz_issues:
            raw_issues = [*raw_issues, *npz_issues]
            result = {**result, 'issues': raw_issues}
            field_corrections = [*field_corrections, *npz_origin_corrections]
    if valid:
        if validation_warnings:
            warn_codes = ', '.join(sorted({str(w.get('code') or 'WARNING') for w in validation_warnings if isinstance(w, dict)}))
            summary_msg = f'当前新输入已通过真实求解器校验（含 {len(validation_warnings)} 条诊断预警：{warn_codes}），请留意 warnings/discretization_diagnostics 后可提交计算。'
        else:
            summary_msg = '当前新输入已通过真实求解器校验，可提交计算。'
    elif primary_error_code == 'WORKER_CRASHED':
        summary_msg = '求解器预检子进程异常崩溃（WORKER_CRASHED），并非 YAML 合法字段名错误；请检查 issues 中的崩溃诊断/UDF代码/网格内存规模，严禁盲猜修改合法字段名重试。'
    elif udf_selftest_report is not None and udf_selftest_report.get('ok') is False:
        summary_msg = '基础输入校验通过，但 UDF 插件自检未通过（切线刚度/客观性/插件契约失败），尚未提交；请根据 udf_selftest 与 issues 修正后重试。'
    elif npz_issues:
        summary_msg = '当前输入未通过求解器校验：' + npz_issues[0]['message'] + ' ' + npz_issues[0]['hint']
    elif field_corrections:
        summary_msg = f'当前输入未通过求解器校验（检出 {len(field_corrections)} 项常见字段名偏差，请严格按 field_corrections 一对一替换为 canonical_path 后重试）。'
    else:
        summary_msg = '当前输入未通过求解器校验，尚未提交；请根据诊断修正或向用户说明选项。'
    resources = (result.get('estimate') or {}).get('resources') or {}
    if any(isinstance(item, dict) and item.get('confidence') == 'low' for item in resources.values()):
        summary_msg += ' 资源估算置信度低，请预留主存与显存余量。'
    if schedule_warning:
        summary_msg += ' ' + schedule_warning['message']
    extra_validation_fields: dict = pruning
    if cad_diagnostics:
        extra_validation_fields['cad_diagnostics'] = cad_diagnostics
    if valid:
        extra_validation_fields['input_origin'] = 'cad' if resolved_cad_source else 'independent'
    if validation_warnings:
        extra_validation_fields['warnings'] = validation_warnings
    if discretization_diagnostics is not None:
        extra_validation_fields['discretization_diagnostics'] = discretization_diagnostics
    if field_corrections:
        extra_validation_fields['field_corrections'] = field_corrections
    if not valid and primary_error_code:
        extra_validation_fields['error_code'] = primary_error_code
        if 'code' not in result:
            extra_validation_fields['code'] = primary_error_code
        if primary_error_code == 'WORKER_CRASHED':
            extra_validation_fields['worker_crashed'] = True
            extra_validation_fields['recovery_guardrail'] = '严禁盲猜篡改合法 Schema 字段名重试；请核查崩溃栈、UDF 插件自检或离散粒子/网格内存规模。'
    return {**result, **extra_validation_fields, 'ok': valid,
            'summary': summary_msg,
            'input_path': str(request_path), 'solver': descriptor['solver'], **saved_parameters, **source_input,
            **({'frozen_input': frozen_input} if valid else {}),
            **({'modeling_advisories': modeling_advisories} if modeling_advisories else {}),
            'preview_policy': 'on_demand' if preview.get('ok') else 'explicit_show_solver_input_preview',
            **({'input_preview': preview} if preview else {}),
            **({'performance_defaults': performance_defaults} if performance_defaults else {}),
            **({'default_policy': dict(frame_count=schedule,
                fields=dict(solid=output_policy.get('solid_output_fields'), water=output_policy.get('water_output_fields')),
                rendering_data_saved=True,
                boundary='Unspecified exterior faces constrain normal velocity; explicit boundaries and water outlets are preserved.')}
               if performance_defaults else {}),
            **({'time_step': dict(owner='solver_cfl', ignored_request=ignored_time_step,
                              note='时间步长由求解器按 CFL 稳定条件自动确定并随计算更新；输入中的 solver.dt / solver.cfl 不生效。')} if native_cfl else {})}


def _follow_up(root, state, job_id, args):
    """Persist intent beside the conversation; never maintain a second job status."""
    folder = root / '.particraft' / 'continuations'
    target = folder / (job_id + '.json')
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError('续办记录不在当前对话内。')
    with path_lock(target):
        if not args.get('follow_up') and not args.get('cancel_follow_up'):
            if job_id in state.get('jobs', {}) and target.is_file():
                return read_json_resilient(target, None)
            return None
        if job_id not in state.get('jobs', {}):
            raise ValueError('只读历史作业不能登记或撤回本对话的自动续办。')
        if args.get('cancel_follow_up'):
            if target.is_file():
                value = read_json_resilient(target, strict=True)
                if isinstance(value, dict) and value.get('state') in {'waiting', 'running'}:
                    value['state'] = 'cancelled'
                    atomic_json(target, value)
            return dict(state='cancelled', job_id=job_id)
        instructions = args['follow_up']
        if not isinstance(instructions, str) or not 1 <= len(instructions.strip()) <= 6000:
            raise ValueError('续办内容须为用户已授权的后处理及原约束。')
        conversation = read_json_resilient(root / 'conversation.json', strict=True)
        workflow_path = root / '.mpm-studio' / 'workflow.json'
        if workflow_path.is_file():
            workflow = read_json_resilient(workflow_path, strict=True)
        else:
            workflow = dict(intentRevision=0, mode='automatic', approvals={}, pending=None)
        if not conversation.get('sessionId'):
            raise ValueError('请先将续办绑定到当前项目的真实会话。')
        if workflow.get('pending'):
            raise ValueError('尚有待用户回答的确认点，未登记自动续办。')
        if target.is_file():
            previous = read_json_resilient(target, strict=True)
            if isinstance(previous, dict) and previous.get('intentRevision') == workflow.get('intentRevision', 0):
                return previous
            if isinstance(previous, dict) and previous.get('state') in {'waiting', 'running'}:
                previous['state'] = 'cancelled'
            digest = hashlib.sha256(json.dumps(previous, sort_keys=True).encode('utf8')).hexdigest()
            atomic_json(folder / 'history' / (digest + '.json'), previous)
        value = dict(id=uuid4().hex, backend='mpm', job_id=job_id,
            workspace_id=state.get('workspace_id'), directory=str(root.resolve()),
            projectId=conversation['project']['id'], sessionId=conversation['sessionId'],
            validation_id=state['jobs'][job_id]['validation_id'], intentRevision=workflow.get('intentRevision', 0),
            instructions=instructions, constraints=workflow, state='waiting',
            created_at=datetime.now(timezone.utc).isoformat())
        revoked = folder / 'revoked.json'
        if revoked.is_file():
            revoked_doc = read_json_resilient(revoked, strict=True)
            if isinstance(revoked_doc, dict) and revoked_doc.get('intentRevision') == value['intentRevision']:
                value['state'] = 'cancelled'
        atomic_json(target, value)
        return value


_LOOPBACK_HOSTS = frozenset({'127.0.0.1', 'localhost', '::1'})


def _is_remote_solver_url(raw_url: str | None) -> bool:
    if not isinstance(raw_url, str) or not raw_url.strip():
        return False
    host = (urlsplit(raw_url.strip()).hostname or '').lower()
    return bool(host) and host not in _LOOPBACK_HOSTS


def _is_local_managed_solver_target(client) -> bool:
    if not isinstance(client, SolverIntegrationClient):
        return False
    for env_key in ('TIANIX_SOLVER_URL', 'SOLVER_API_URL'):
        if _is_remote_solver_url(os.environ.get(env_key)):
            return False
    base_url = getattr(client, 'base_url', None)
    if _is_remote_solver_url(base_url):
        return False
    if any(
        (os.environ.get(key) or '').strip()
        for key in (
            'PARTICRAFT_LOCAL_SOLVER',
            'PARTICRAFT_RUNTIME_ROOT',
            'MPM_STUDIO_BRIDGE_URL',
            'PARTICRAFT_SHARED_CUDA_DIR',
            'PARTICRAFT_CUDA_ROOT',
        )
    ):
        return True
    if isinstance(base_url, str) and base_url.strip():
        parsed = urlsplit(base_url.strip())
        if (parsed.hostname or '').lower() in _LOOPBACK_HOSTS and parsed.port == 18788:
            return True
    return False


def _check_local_cuda_for_submission(client, validation_id: str | None = None) -> dict | None:
    if not _is_local_managed_solver_target(client):
        return None
    from tianix_solver_sdk.solver_discovery import build_cuda_runtime_missing_payload
    from . import cuda_setup, environment_tools

    cuda_root = cuda_setup.default_shared_cuda_root()
    cuda_state = cuda_setup.status(cuda_root)
    if cuda_state == 'ready':
        # Ensure newly downloaded shared CUDA is hot-activated in current process & local gateway without restart.
        active = cuda_setup.active_runtime(cuda_root)
        if active is not None and (
            (os.environ.get('PARTICRAFT_CUDA_ROOT') or '').strip() != str(cuda_root)
            or not (os.environ.get('CUDA_PATH') or '').strip()
        ):
            environment_tools.hot_activate_cuda_runtime(cuda_root, restart_upstream=False)
        return None
    if cuda_state not in ('missing', 'runtime-error'):
        return None
    # A filesystem-only diagnosis must not override a failed shared runtime probe.
    download_size_mb = round(sum(item[2] for item in cuda_setup.WHEELS) / (1024 * 1024))
    return build_cuda_runtime_missing_payload(
        {
            'cuda_status': cuda_state,
            'download_size_mb': download_size_mb,
            'shared_cuda_dir': str(cuda_root),
            'missing_components': ['cudart64_12.dll', 'nvrtc64_120_0.dll'],
        },
        validation_id=validation_id,
    )


def _submit(root, client, state, args, adapter):
    if preprocessing_only():
        return unavailable()
    validation_id = args.get('validation_id', 'current')
    if validation_id == 'current':
        validation_id = state.get('validation_id')
    if not validation_id or validation_id not in state.get('validations', {}):
        raise ValueError('请先校验当前输入；不会使用旧引擎或旧项目的校验。')
    if blocked := stale_validation_error(root, state, args):
        return blocked
    if args.get('analysis_id') and args['analysis_id'] != state['validations'][validation_id].get('analysis_id'):
        raise ValueError('提交的分析与已校验输入来源不一致，请校验本次完整输入；未重绑历史来源。')
    title = str(args.get('title') or state.get('title') or '').strip()
    if not title:
        raise ValueError('请根据当前模型和目的提供清楚的作业名称。')
    cuda_gate = _check_local_cuda_for_submission(client, validation_id)
    if cuda_gate is not None:
        return cuda_gate
    if adapter is not None:
        blocked = adapter.checkpoint('physics', '请确认物理条件并开始计算', '当前新输入已通过求解器校验；确认后按原参数提交。',
                                     subject_override=validation_id)
        if blocked:
            return blocked
    # The default key recovers the selected attempt; an explicit key is a
    # caller decision for the public API. Keep every key, including attempts
    # whose response was lost, instead of replacing a single recovery slot.
    bindings = state.setdefault('submissions', {})
    binding = bindings.setdefault(validation_id, {})
    attempts = binding.setdefault('attempts', {})
    legacy_key = binding.get('idempotency_key')
    if legacy_key:
        attempts.setdefault(legacy_key, dict(title=binding.get('title'), job_ids=[]))
    for known_job_id, known in state.get('jobs', {}).items():
        known_key = known.get('idempotency_key')
        if known.get('validation_id') == validation_id and known_key:
            known_attempt = attempts.setdefault(known_key, dict(title=known.get('title'), job_ids=[]))
            if known_job_id not in known_attempt['job_ids']:
                known_attempt['job_ids'].append(known_job_id)
    current_job = state.get('jobs', {}).get(state.get('job_id'), {})
    current_key = current_job.get('idempotency_key') if current_job.get('validation_id') == validation_id else None
    key = args.get('idempotency_key') or binding.get('idempotency_key') or current_key or uuid4().hex
    attempt = attempts.setdefault(key, dict(title=title, job_ids=[]))
    binding.update(idempotency_key=key, title=title)
    snapshot = engineering.capture_submission(root, validation_id, require_current_model=adapter is not None)
    request = dict(title=title, requested_at=time.time(), outcome='unknown',
                   engineering_snapshot_sha256=snapshot['snapshot_sha256'])
    attempt.setdefault('requests', []).append(request)
    _save(root, state)
    try:
        accepted = next((item.get('job_id') for item in reversed(attempt['requests'])
                         if item.get('outcome') == 'accepted' and item.get('job_id')), None)
        if accepted:
            result = _checked_job(client, accepted)
        else:
            # No job ID was returned. The protocol reconciles the original key
            # against this validation atomically, including a lost HTTP response.
            result = client.submit(validation_id, key, title=title)
        if (result.get('validation_id', validation_id) != validation_id
                or result.get('workspace_id', client.workspace_id) != client.workspace_id):
            raise ValueError('提交回执与所选校验或工作区不一致。')
        result = sanitize_public_error_payload(result)
    except Exception as error:
        request['error_type'] = type(error).__name__
        if isinstance(error, SolverIntegrationError):
            request.update(http_status=error.status, code=error.code, retryable=error.retryable)
            if error.status is not None and error.code != 'REQUEST_OUTCOME_UNKNOWN':
                request['outcome'] = 'error'
        _save(root, state)
        raise
    job_id = result['job_id']
    request.update(outcome='accepted', job_id=job_id)
    if job_id not in attempt['job_ids']:
        attempt['job_ids'].append(job_id)
    state.update(job_id=job_id, idempotency_key=key)
    previous = state.setdefault('jobs', {}).get(job_id, {})
    state['jobs'][job_id] = dict(previous, validation_id=validation_id, idempotency_key=key, title=title,
                               event_cursor=previous.get('event_cursor', 0), status=result['status'],
                               status_checked_at=time.time(),
                               engineering_snapshot_sha256=snapshot['snapshot_sha256'])
    _save(root, state)
    engineering.bind_job(root, job_id, validation_id)
    engineering.reconcile(root)
    _authority(root, job_id=job_id, validation_id=validation_id, workspace_id=client.workspace_id,
               integration_workspace=client.workspace_id)
    selected = state['validations'][validation_id]
    try:
        follow_up = _follow_up(root, state, job_id, args)
    except (ValueError, OSError, KeyError) as error:
        # The submission is real even when registering its optional follow-up fails.
        follow_up = dict(state='failed', error=str(error))
    return dict(ok=True, summary=f'“{title}”的提交请求已受理，本次回执记录的状态为 {result["status"]}。最新进度见作业链接。', job_id=job_id, status=result['status'], job=result,
                job_link=f'tianix-job:mpm:{job_id}', solver=selected.get('solver'), monitoring='desktop_background',
                validation_id=validation_id, frozen_input=selected.get('frozen_input'), analysis_id=selected.get('analysis_id'),
                follow_up=follow_up)


def _checked_job(client, job_id, command=None):
    job = client.command(job_id, command) if command else client.job(job_id)
    workspace = getattr(client, 'workspace_id', None)
    if job.get('job_id') != job_id or (workspace and job.get('workspace_id', workspace) != workspace):
        raise ValueError('作业或工作区身份与当前引用不一致。')
    return sanitize_public_error_payload(job)


def _manifest(root, client, state, job_id):
    from . import result_sources
    value = result_sources.read_manifest(client, job_id)
    name = 'result-manifest.json'
    if isinstance(client, result_sources.PinnedResults):
        name = 'result-manifest-' + hashlib.sha256(value['revision'].encode()).hexdigest() + '.json'
    path = root / 'results' / job_id / name
    atomic_json(path, value)
    engineering.reconcile(root)
    return value, path


def _result_overview(client, manifest):
    """Facts from complete sample indices; inline prefixes are not endpoints."""
    from . import native_results
    overview = []
    for dataset in manifest.get('datasets', []):
        index = dataset.get('sample_index') or {}
        inline = index.get('inline') or []
        item = dict(dataset_id=dataset.get('id', dataset.get('dataset_id')),
                    declared_sample_count=index.get('count'), inline_count=len(inline),
                    complete_index_resolved=False, first_sample=None, last_sample=None)
        try:
            count = index.get('count')
            if not isinstance(count, int) or isinstance(count, bool) or count < 0:
                raise ValueError('数据集缺少有效的完整样本数量。')
            external = len(inline) != count
            reference = index.get('artifact')
            if external:
                digest = (reference or {}).get('sha256', '')
                if (not isinstance(reference, dict) or not reference.get('artifact_id')
                        or not isinstance(digest, str) or len(digest) != 64
                        or any(c not in '0123456789abcdef' for c in digest)):
                    raise ValueError('完整样本索引缺少可核对的资产身份或SHA-256，未使用inline前缀作为末态。')
            samples = native_results.samples(client, dataset)
            if any(not isinstance(s.get('id'), str) or not isinstance(s.get('coordinates'), dict) for s in samples):
                raise ValueError('完整样本索引缺少真实样本ID或坐标。')
            endpoint = lambda s: dict(id=s['id'], coordinates=s['coordinates'].copy())
            item.update(complete_index_resolved=True, sample_count=len(samples),
                        inline_complete=not external,
                        complete_index=dict(source='sample_index.artifact' if external else 'sample_index.inline',
                                            artifact=dict(reference) if external else None),
                        first_sample=endpoint(samples[0]) if samples else None,
                        last_sample=endpoint(samples[-1]) if samples else None)
        except (ValueError, KeyError, TypeError, AttributeError, OSError, RuntimeError) as error:
            item['error'] = dict(error_type=type(error).__name__, message=str(error))
        overview.append(item)
    return overview


def _result_query(client, manifest, args, display_options):
    """Page original metadata without treating an inline prefix as complete."""
    from . import native_results
    kind = args.get('query', 'datasets')
    if kind not in ('datasets', 'fields', 'samples', 'artifacts', 'display_sources'):
        raise ValueError('未知结果目录类型。')
    offset, limit = args.get('offset', 0), args.get('limit', 40)
    if (type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 200):
        raise ValueError('结果分页需要非负offset及1至200的limit。')
    datasets = manifest.get('datasets', [])
    def spatial(dataset):
        return any((f.get('association') or {}).get('spatial') for f in dataset.get('fields', []))
    def phases(dataset):
        return {str(v) for v in [dataset.get('phase'), *[
            (f.get('association') or {}).get(key) for f in dataset.get('fields', [])
            for key in ('phase', 'entity_set')]] if v is not None}
    selected = [d for d in datasets
                if (not args.get('dataset_id') or d.get('id') == args['dataset_id'])
                and (not args.get('phase') or args['phase'] in phases(d))
                and (not args.get('field_id') or any(f.get('id') == args['field_id'] for f in d.get('fields', [])))]
    # Stable ordering: spatial fields precede potentially enormous history tables.
    selected.sort(key=lambda d: not spatial(d))
    def compact(dataset):
        index = dataset.get('sample_index') or {}
        return {**{k: v for k, v in dataset.items() if k not in ('sample_index', 'fields')},
                'field_count': len(dataset.get('fields', [])),
                'sample_index': {**{k: v for k, v in index.items() if k != 'inline'},
                                 'inline_count': len(index.get('inline') or []), 'inline_included': False}}
    if kind == 'datasets':
        rows = [compact(d) for d in selected]
    elif kind == 'fields':
        rows = [dict(dataset_id=d.get('id'), field=f) for d in selected for f in d.get('fields', [])
                if not args.get('field_id') or f.get('id') == args['field_id']]
    elif kind == 'samples' and args.get('source_id'):
        sources = [s for s in display_options.get('sources', []) if s.get('id') == args['source_id']
                   and (not args.get('phase') or s.get('phase') == args['phase'])]
        if not sources: raise ValueError('所选显示源不存在于当前结果版本。')
        rows = [dict(source_id=s['id'], sample=sample) for s in sources for sample in s.get('samples', [])]
    elif kind == 'samples':
        rows = [dict(dataset_id=d.get('id'), sample=s) for d in selected for s in native_results.samples(client, d)]
    elif kind == 'artifacts':
        allowed = None
        if any(args.get(key) for key in ('dataset_id', 'phase', 'field_id')):
            allowed = {r['artifact_id'] for d in selected for r in _references(d)}
            for d in selected:
                allowed.update(r['artifact_id'] for s in native_results.samples(client, d) for r in _references(s))
        rows = [a for a in manifest.get('artifacts', [])
                if (allowed is None or a.get('artifact_id') in allowed)
                and (not args.get('role') or a.get('role') == args['role'])]
    else:
        rows = [{**{k: v for k, v in s.items() if k != 'samples'}, 'sample_count': len(s.get('samples', [])),
                 'first_sample': (s.get('samples') or [None])[0], 'last_sample': (s.get('samples') or [None])[-1]}
                for s in display_options.get('sources', [])
                if (not args.get('phase') or s.get('phase') == args['phase'])
                and (not args.get('source_id') or s.get('id') == args['source_id'])]
    total = len(rows)
    needle = str(args.get('search') or '').casefold()
    if needle:
        rows = [r for r in rows if needle in json.dumps(r, ensure_ascii=False).casefold()]
    page = rows[offset:offset + limit]
    overview_datasets = selected
    if not args.get('full'):
        if kind == 'datasets':
            ids = {d.get('id') for d in page}
            overview_datasets = [d for d in selected if d.get('id') in ids]
        elif kind in ('fields', 'samples') and not args.get('source_id'):
            ids = {row['dataset_id'] for row in page}
            overview_datasets = [d for d in selected if d.get('id') in ids][:40]
        else:
            overview_datasets = selected[:40]
    overview = _result_overview(client, {**manifest, 'datasets': overview_datasets})
    for dataset, item in zip(overview_datasets, overview):
        item.update(spatial=spatial(dataset), phases=sorted(phases(dataset)), field_count=len(dataset.get('fields', [])))
    return overview, dict(kind=kind, total_count=total, matched_count=len(rows), offset=offset, limit=limit,
        items=page, next_offset=offset + len(page) if offset + len(page) < len(rows) else None,
        overview_scope=dict(matched_datasets=len(selected), returned_datasets=len(overview),
                            all_datasets_included=len(overview) == len(selected)),
        job_id=manifest['job_id'], manifest_revision=manifest.get('revision'))


def _references(value):
    if isinstance(value, dict):
        if isinstance(value.get('artifact_id'), str):
            yield value
        for child in value.values():
            yield from _references(child)
    elif isinstance(value, list):
        for child in value:
            yield from _references(child)


def _download_references(root, client, state, job_id, requested):
    value = None
    try:
        value, _ = _manifest(root, client, state, job_id)
    except SolverIntegrationError as error:
        if error.status != 409 or error.code not in {'RESULT_NOT_READY', 'RESULTS_NOT_READY'}:
            raise
    refs = {ref['artifact_id']: ref for ref in _references(value)}
    metadata = {item['artifact_id']: item for item in (value or {}).get('artifacts', [])}
    missing = set(requested) - refs.keys()
    origin = {}
    if missing:
        job = client.job(job_id)
        if (job.get('job_id') != job_id or not client.workspace_id
                or job.get('workspace_id') != client.workspace_id):
            raise ValueError('诊断资产的作业或工作区身份与当前引用不一致。')
        diagnostics = {}
        for item in job.get('diagnostic_artifacts') or []:
            if not isinstance(item, dict) or item.get('artifact_id') not in missing:
                continue
            key, digest = item['artifact_id'], item.get('sha256')
            if (not isinstance(digest, str) or len(digest) != 64
                    or any(char not in '0123456789abcdef' for char in digest)):
                raise ValueError('公开诊断资产缺少有效的SHA-256，未开始下载。')
            if key in diagnostics and diagnostics[key]['sha256'] != digest:
                raise ValueError('同一诊断资产ID含不同摘要，未开始下载。')
            diagnostics[key] = item
        if missing - diagnostics.keys():
            raise ValueError('批量请求包含不属于当前结果清单或作业诊断的资产，未开始下载。')
        refs.update(diagnostics)
        metadata.update(diagnostics)
        origin = dict(source_kind='result_manifest_and_job_diagnostics' if value is not None else 'job_diagnostics',
                      job_status=job.get('status'),
                      **({'job_error': sanitize_public_error_payload(job['error'])} if job.get('error') else {}),
                      diagnostic_artifacts=[sanitize_public_error_payload(d) for d in diagnostics.values()])
    return value or {}, refs, metadata, origin


def _download_public_diagnostic(client, identity, expected, suffix, cached_path=None):
    raw = cached_path.read_bytes() if cached_path is not None and cached_path.is_file() else None
    if raw is None or hashlib.sha256(raw).hexdigest() != expected:
        with TemporaryDirectory(prefix='particraft-diagnostic-') as directory:
            target = Path(directory) / ('diagnostic' + suffix)
            client.download_artifact(identity, target, expected)
            raw = target.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError('下载资产的完整字节摘要校验失败。')
    text = raw.decode('utf-8-sig', errors='replace')
    if suffix == '.json':
        try:
            parsed = json.loads(text)
        except ValueError:
            pass
        else:
            cleaned = sanitize_public_error_payload(parsed, _in_error_context=True)
            return (json.dumps(cleaned, ensure_ascii=False, indent=2) + '\n').encode('utf-8') if cleaned != parsed else raw
    if has_internal_leak(text):
        return (sanitize_public_error_text(text) + '\n').encode('utf-8')
    return raw


def _result_reference_args(root, args, adapter):
    if args.get('manifest_path'):
        attachment = (root / args['manifest_path']).resolve()
        if not attachment.is_relative_to(root.resolve()):
            allowed = adapter.workflow().get('allowedImports', []) if adapter is not None else []
            if attachment not in {Path(p).resolve() for p in allowed}:
                raise ValueError('结果清单不在当前对话内，也不是用户已授权附件。')
            # Capture immutable bytes now. Publish them only after the public
            # job, original workspace, input and requested revision are verified.
            raw = attachment.read_bytes()
            attached = json.loads(raw.decode('utf-8-sig'))
            if (not isinstance(attached, dict) or args.get('job_id', 'current') not in ('current', attached.get('job_id'))
                    or args.get('manifest_revision') not in (None, attached.get('revision'))):
                raise ValueError('所引用附件与请求作业或版本不一致。')
            target = contained(root, '.particraft/result-sources/attachments/' + hashlib.sha256(raw).hexdigest() + '.json')
            args = {**args, 'manifest_path': str(target), '_attached_bytes': raw}
    return args


def _result_context(root, args):
    from . import result_sources
    revision = args.get('manifest_revision')
    result_sources.check_revision(revision)
    state = _load(root)
    key = args.get('job_id', 'current')
    if not args.get('manifest_path') and isinstance(key, str) and key.startswith('unified-local-'):
        from . import unified_results
        client = unified_results.reopen(root, key, args.get('manifest_revision'))
        if client is None:
            raise ValueError('找不到该项目内已导入的统一 MPM 结果。')
        return client, state, key, client.source
    if key == 'current' and not args.get('manifest_path'):
        key = state.get('job_id')
    if key in state.get('jobs', {}) and not args.get('manifest_path'):
        if not state.get('workspace_id'):
            raise ValueError('当前作业缺少原工作区引用；读取不会创建替代工作区。')
        workspace = state['workspace_id']
        record = state['jobs'][key]
        if (args.get('workspace_id', workspace) != workspace
                or (isinstance(record, dict) and record.get('workspace_id', workspace) != workspace)):
            raise ValueError('请求作业与原工作区身份不一致。')
        client, state = _client(root)  # Existing owned workspace; never registers a replacement.
        if (state.get('workspace_id') != workspace or getattr(client, 'workspace_id', workspace) != workspace
                or key not in state.get('jobs', {})):
            raise ValueError('当前作业与原工作区引用不一致。')
        if revision is not None:
            client = result_sources.PinnedResults(client, key, revision, workspace)
        return client, state, key, None
    client, source = result_sources.open_reference(root, {**args, 'job_id': key or 'current'})
    return client, state, source['job_id'], source


def _checked_result_context(root, args, view_guard):
    """Keep the navigation check on the request's reader, never on a shared client."""
    from .result_sources import PinnedResults

    if view_guard is not None:
        view_guard()
    client, state, job_id, source = _result_context(root, args)
    if view_guard is not None:
        if source is None and args.get('manifest_revision') is None:
            # A latest-field request has no revision until the first read. Bind
            # its guard to that snapshot only, never to the shared transport.
            from . import native_results
            client = native_results.snapshot_view(client, job_id, args)
            if not isinstance(client, native_results.SnapshotView):
                return client, state, job_id, source
        elif not isinstance(client, PinnedResults):
            raise ValueError('当前视图已失去原作业的版本绑定。')
        view_guard()
        client.view_guard = view_guard
    return client, state, job_id, source



def _complete_in_turn_continuation(root: Path, state: dict, job_id: str) -> None:
    """Mark a waiting continuation completed when post-processing already ran inside the current turn."""
    if not isinstance(job_id, str) or job_id not in (state.get('jobs') or {}):
        return
    target = Path(root) / '.particraft' / 'continuations' / f'{job_id}.json'
    with path_lock(target):
        if not target.is_file():
            return
        value = read_json_resilient(target, None)
        if isinstance(value, dict) and value.get('state') == 'waiting':
            value['state'] = 'completed'
            value['completed_in_turn'] = True
            value['completed_at'] = datetime.now(timezone.utc).isoformat()
            atomic_json(target, value)


def _show_result(root, args, client, job_id, source, adapter):
    from . import native_geometry, native_results, precision_cad, result_sources
    # Local imports publish their view through the native receipt. The desktop
    # workflow route checks authority for a submitted or public read-only job.
    client = native_results.snapshot_view(client, job_id, args)
    indexed = isinstance(client, native_results.SnapshotView)
    view_identity = dict(jobId=job_id)
    if args.get('manifest_revision'):
        view_identity['manifestRevision'] = args['manifest_revision']
    elif isinstance(client, result_sources.PinnedResults):
        view_identity['manifestRevision'] = client.manifest['revision']
    if not indexed and adapter is not None and (source or {}).get('kind') != 'unified-local-run':
        if source is None and not isinstance(client, result_sources.PinnedResults):
            client = result_sources.PinnedResults(client, job_id, None)
    missing_legacy_error = None
    try:
        result = native_results.show(root, {key: value for key, value in args.items() if key != 'display_budget'}, client, job_id)
    except (FileNotFoundError, ValueError) as exc:
        msg = str(exc)
        if not indexed and precision_cad.available() and (
            isinstance(exc, FileNotFoundError)
            or 'reader.json' in msg
            or '缺少产品捆绑的全量结果读取环境' in msg
            or '运行环境未准备完成' in msg
        ):
            missing_legacy_error = exc
            result = dict(ok=False, reason='missing_runtime', error=msg)
        else:
            raise
    if not indexed and result.get('ok') and adapter is not None and (source or {}).get('kind') != 'unified-local-run':
        adapter.workflow('/show-native-result', **view_identity)
    state = _load(root)
    manifest_complete = True
    fallback = result.get('ok') is False and result.get('reason') in (
        'missing_runtime', 'viewport_unavailable', 'native_quitting')
    select_fallback = fallback and any(key in args for key in ('sample_id', 'frame_index', 'field_id', 'layers'))
    if indexed or precision_cad.available():
        try:
            manifest = client.results(job_id)
            manifest_complete = manifest.get('complete') is not False
            solver_id = ((manifest.get('provenance') or {}).get('solver') or manifest.get('solver') or {}).get('id')
            job_title = ((state.get('jobs') or {}).get(job_id) or {}).get('title') or job_id
            if solver_id == 'mpm.unified.implicit' or (result.get('ok') is False and result.get('reason') == 'missing_runtime'):
                if select_fallback:
                    # Reuse the independent catalog to resolve sparse samples by identity,
                    # not by ordinal position in the merged multi-phase timeline.
                    client = native_results.SnapshotView(client, job_id, manifest)
                    manifest = client.manifest
                    result.update(native_results.indexed_selection(root, args, client, job_id))
                dual = precision_cad.materialize_unified_dual_phase_series(
                    root, client, job_id, manifest, title=job_title,
                    selection=result if indexed or select_fallback else None)
            else:
                dual = None
        except Exception:
            if indexed or select_fallback:
                raise
            manifest = None
            manifest_complete = False
            dual = None
        if indexed and not dual:
            raise ValueError('未找到可播放的统一结果快照。')
        indexed_fields = result.pop('_indexed_fields', None)
        if dual is not None and (indexed or fallback):
            if adapter is not None and (source or {}).get('kind') != 'unified-local-run':
                if indexed or select_fallback:
                    view_identity['manifestRevision'] = manifest['revision']
                    if indexed_fields:
                        view_identity['fieldSelection'] = dict(framePath=dual['selected_frame_path'], fields=indexed_fields)
                    guard = getattr(client, 'view_guard', None)
                    if guard is not None:
                        guard()
                adapter.workflow('/show-native-result', **view_identity)
            if result.get('catalog_path'):
                base = native_geometry.provider_paths(root, 'native')
                native_geometry.atomic_json(base / 'result-view.json', dict(catalog_path=result['catalog_path']))
            ready_note = f"已缓存 {dual.get('ready_frame_count', dual['frame_count'])} 帧，其余按需读取。" if dual.get('materialization') == 'on_demand' else ''
            in_prog_note = '（作业仍在后台运行，此为当前已输出中间帧的实时快照）' if not manifest_complete else ''
            result = {
                **{k: v for k, v in result.items() if k not in ('error', 'reason')},
                'ok': True,
                'status': 'registered' if indexed else 'applied',
                'applied': not indexed,
                'pending': False,
                'in_progress': not manifest_complete,
                'presenter': 'precision_cad_dual_phase',
                'dual_phase_series': dual,
                'selected_frame_path': dual.get('selected_frame_path'),
                'job_id': job_id,
                'manifest_revision': manifest.get('revision') if isinstance(manifest, dict) else None,
                'job_link': f'tianix-job:mpm:{job_id}',
                'summary': (
                    f"已登记独立三维结果序列（共 {dual['frame_count']} 帧，包含 {', '.join(dual['phases'])} 相）{in_prog_note}。{ready_note}"
                    "请以右侧视口实际绘制的帧为准。"
                ),
            }
        elif dual is not None and result.get('ok'):
            result = {**result, 'dual_phase_series': dual}
    if missing_legacy_error is not None and not result.get('ok'):
        raise missing_legacy_error
    if source is None and result.get('ok') and manifest_complete:
        _complete_in_turn_continuation(root, state, job_id)
    engineering.reconcile(root)
    return {**result, 'result_source': source}


def _result_view_phase_facts(ordered, field_id):
    # Entity-set IDs and dataset labels are not material/phase declarations.
    values, complete = set(), True
    for sample in ordered:
        if field_id not in sample.get('field_ids', []):
            continue
        declared = {rep.get('metadata', {}).get('phase') for rep in sample.get('representations', [])
                    if field_id in rep.get('field_ids', [])}
        declared = {value for value in declared if isinstance(value, str) and value}
        complete = complete and len(declared) == 1
        values.update(declared)
    return dict(phases=sorted(values), unambiguous=complete and len(values) == 1)


def _selected_result_view(root, context):
    """Resolve a displayed source without changing the current compute job."""
    from . import native_geometry, native_results
    live = native_results.active(root) or native_results.view_state(root)
    if live:
        if (live.get('export') or {}).get('busy'):
            raise ValueError('当前结果视图正在准备或导出，请等待完成后再调整显示。')
        if live.get('pending'):
            # Preserve the in-flight selection instead of routing another
            # load through the old scene or the current compute job.
            return context, live
        if live.get('error'):
            raise ValueError('当前结果显示存在错误，未切换到其他作业：' + str(live['error']))
        if live.get('available') and live.get('job_id'):
            if not live.get('catalog_path') or not live.get('manifest_revision'):
                raise ValueError('当前显示结果缺少可核验的来源，未切换到其他作业。')
            return dict(context, job_id=live['job_id'], manifest_revision=live['manifest_revision']), live
    base = native_geometry.provider_paths(root, 'native')
    saved_path = base / 'result-view.json'
    if saved_path.is_file():
        saved = native_geometry.read_json(saved_path)
        path = Path(saved.get('catalog_path') or '').resolve()
        if not saved.get('catalog_path') or not path.is_relative_to((root / '.particraft/results').resolve()):
            raise ValueError('已保存结果的显示来源不可核验，未切换到当前计算作业。')
        catalog = native_geometry.read_json(path)
        manifest_path = Path(catalog.get('manifest_path') or '').resolve()
        if not manifest_path.is_relative_to(root.resolve()):
            raise ValueError('已保存结果清单不属于当前对话，未切换来源。')
        manifest = native_geometry.read_json(manifest_path)
        if (catalog.get('schema') != 'particraft-native-result-cache/v1' or not catalog.get('job_id')
                or not catalog.get('manifest_revision') or manifest.get('job_id') != catalog['job_id']
                or manifest.get('revision') != catalog['manifest_revision']):
            raise ValueError('已保存结果的清单或版本不可核验，未切换到其他作业。')
        current = dict(job_id=catalog['job_id'], manifest_revision=catalog['manifest_revision'],
                       catalog_path=str(path), dataset_id=(catalog.get('dataset') or {}).get('id'),
                       sample_id=catalog.get('selected_sample_id'), field_id=catalog.get('selected_field_id'),
                       component=catalog.get('component', 'magnitude'))
        return dict(context, job_id=current['job_id'], manifest_revision=current['manifest_revision']), current
    remembered = context.get('nativeResultView') or {}
    if isinstance(remembered, dict) and remembered.get('jobId'):
        selected = dict(context, job_id=remembered['jobId'])
        if remembered.get('manifestRevision'): selected['manifest_revision'] = remembered['manifestRevision']
        return selected, None
    return context, None


def _current_display_source(root, client, manifest, current=None):
    """Retain the actually applied source, only for this exact job/version."""
    from . import full_results, native_geometry, native_results
    current = current if current is not None else native_results.active(root)
    if (not current or current.get('job_id') != manifest['job_id']
            or current.get('manifest_revision') != manifest.get('revision')):
        return {}
    path = Path(current.get('catalog_path') or '').resolve()
    if not path.is_relative_to((root / '.particraft/results').resolve()):
        raise ValueError('当前结果显示来源不属于此对话，未静默切换来源。')
    catalog = native_geometry.read_json(path)
    if (catalog.get('schema') != 'particraft-native-result-cache/v1'
            or catalog.get('job_id') != manifest['job_id'] or catalog.get('manifest_revision') != manifest['revision']
            or (catalog.get('dataset') or {}).get('id') != current.get('dataset_id')):
        raise ValueError('当前已显示结果的作业、版本或数据集身份不一致。')
    selection = dict(dataset_id=catalog['dataset']['id'])
    selection['field_id'], selection['component'] = current.get('field_id'), current.get('component', 'magnitude')
    if catalog.get('display_mode') == 'on_demand':
        dataset = next((d for d in manifest['datasets'] if d['id'] == selection['dataset_id']), None)
        sample = native_results.indexed_sample(catalog, current.get('sample_id'))
        if not dataset or not any(row['id'] == sample['id'] and row['coordinates'] == sample['coordinates']
                                  and selection['field_id'] in row['field_ids']
                                  for row in native_results.samples(client, dataset)):
            raise ValueError('已登记样本不属于当前公开索引。')
        return selection
    if catalog.get('display_mode') == 'sampled':
        # Legacy selections retain their dataset, field and component on upgrade.
        return selection
    sample = next((item for item in catalog['samples'] if item['id'] == current.get('sample_id')), None)
    request_path = Path((sample or {}).get('full_source_request') or '').resolve()
    expected = path.parent / 'sources' / (native_results._hash(str(current.get('sample_id'))) + '.json')
    if sample is None or request_path != expected:
        raise ValueError('当前已显示帧缺少可核对的完整来源。')
    source = native_geometry.read_json(request_path)
    representation = source.get('representation') or {}
    if (source.get('schema') != 'particraft-full-result-source/v1' or source.get('job_id') != manifest['job_id']
            or source.get('manifest_revision') != manifest['revision']
            or source.get('dataset') != {key: catalog['dataset'][key] for key in ('id', 'fields')}
            or (source.get('sample') or {}).get('id') != sample['id']
            or representation not in source['sample'].get('representations', [])
            or representation.get('format_id') not in full_results.FULL_FORMATS):
        raise ValueError('当前已显示帧与冻结数据来源不一致。')
    if not source.get('display_source'):
        dataset = next((item for item in manifest['datasets'] if item['id'] == selection['dataset_id']), None)
        original = next((item for item in native_results.samples(client, dataset)
                         if item['id'] == sample['id']), None) if dataset else None
        if (dataset is None or source['dataset'] != {key: dataset[key] for key in ('id', 'fields')}
                or original != source['sample'] or representation not in original.get('representations', [])):
            raise ValueError('当前已显示来源与公开数据集、样本或资产身份不一致。')
    selection['source_format'] = representation['format_id']
    return selection


def set_result_view(root: Path, args: dict, context: dict, adapter=None, *, view_guard=None):
    """Map the common view command to actual public field/sample identities."""
    from . import native_results
    target_context, displayed = _selected_result_view(root, context)
    remembered = context.get('nativeResultView') or {}
    revision = context.get('manifest_revision', remembered.get('manifestRevision'))
    if remembered.get('manifestRevision') not in (None, revision):
        raise ValueError('视图上下文包含不一致的清单版本。')
    if 'manifest_revision' in args:
        requested = args['manifest_revision']
        if not isinstance(requested, str) or not requested.strip():
            raise ValueError('请求的清单版本为空。')
        if context.get('manifest_revision') not in (None, requested):
            raise ValueError('视图上下文与请求的清单版本不一致。')
        if remembered.get('manifestRevision') not in (None, requested):
            from . import result_sources
            job = remembered.get('jobId')
            if (remembered.get('readOnly') or context.get('manifest_path')
                    or job not in (_load(root).get('jobs') or {}) or result_sources.selected(root) == job):
                raise ValueError('已冻结的结果来源不能切换版本。')
        revision = requested
    if revision is not None:
        chosen = context.get('job_id')
        if chosen in (None, 'current'):
            chosen = remembered.get('jobId') or target_context.get('job_id', 'current')
        if remembered.get('jobId') not in (None, chosen):
            raise ValueError('视图上下文包含不一致的作业身份。')
        if remembered.get('workspaceId') is not None:
            if context.get('workspace_id', remembered['workspaceId']) != remembered['workspaceId']:
                raise ValueError('视图上下文包含不一致的工作区身份。')
            context = dict(context, workspace_id=remembered['workspaceId'])
        if displayed:
            if displayed.get('pending'):
                if (displayed.get('requested_manifest_revision', displayed.get('manifest_revision')) != revision
                        or chosen not in ('current', displayed.get('requested_job_id', displayed.get('job_id')))):
                    raise ValueError('当前加载的作业或版本与请求不一致。')
            elif chosen not in ('current', displayed.get('job_id')) and 'manifest_revision' in args:
                raise ValueError('当前显示作业与请求作业身份不一致。')
            elif displayed.get('manifest_revision') != revision or chosen not in ('current', displayed.get('job_id')):
                displayed = None
        target_context = dict(context, job_id=chosen, manifest_revision=revision)
    if displayed and displayed.get('pending'):
        from . import native_geometry
        request = native_geometry.read_json(native_geometry.provider_paths(root, 'native') / 'result-request.json')
        if request.get('request_id'):
            return native_results.display_status(root, request['request_id'], wait_seconds=3)
        return dict(ok=True, status='loading', pending=True, display_requested=False,
                    summary='当前结果仍在加载，未重复加载或切换其他作业。',
                    wait_condition=displayed.get('wait_condition') or 'matching_scene_applied',
                    **{key: displayed[key] for key in ('job_id', 'manifest_revision', 'dataset_id', 'sample_id',
                        'requested_job_id', 'requested_manifest_revision', 'requested_dataset_id', 'requested_sample_id') if key in displayed})
    client, state, job_id, source = _checked_result_context(root, target_context, view_guard)
    if target_context.get('job_id') not in (None, 'current', job_id):
        raise ValueError('当前显示作业与公开结果上下文不一致，未切换到其他作业。')
    client = native_results.snapshot_view(client, job_id, args)
    manifest = client.results(job_id)
    if target_context.get('manifest_revision') and manifest.get('revision') != target_context['manifest_revision']:
        raise ValueError('当前显示结果的版本与公开清单不一致，未切换到其他结果。')
    if manifest.get('job_id') != job_id:
        raise ValueError('结果清单的作业身份不一致。')
    spatial_layers = [d for d in manifest.get('datasets', [])
                      if any(f.get('association', {}).get('spatial') for f in d.get('fields', []))]
    if args.get('layers') or (len(spatial_layers) > 1 and (not args.get('field') or (displayed or {}).get('layers'))):
        options = {key: args[key] for key in ('dataset_id', 'frame', 'component', 'color_range', 'source_format', 'layers') if key in args}
        if target_context.get('manifest_revision'):
            options['manifest_revision'] = target_context['manifest_revision']
        if args.get('field'): options['field_id'] = args['field']
        phase = args.get('phase', 'all')
        if phase != 'all':
            candidates = [d for d in spatial_layers if (not args.get('field') or any(f['id'] == args['field'] for f in d['fields']))
                          and _result_view_phase_facts(native_results.samples(client, d), args.get('field') or d['fields'][0]['id']).get('phases') == [phase]]
            if len(candidates) != 1: raise ValueError('所选材料相与字段或数据集不唯一。')
            if options.get('dataset_id', candidates[0]['id']).removeprefix('vtu:') != candidates[0]['id']:
                raise ValueError('所选图层与材料相不一致。')
            options.setdefault('dataset_id', candidates[0]['id'])
        return _show_result(root, options, client, job_id, source, adapter)
    if not args.get('field'):
        raise ValueError('请选择真实字段ID，或通过layers指定需要调整的图层。')
    explicit_format = args.get('source_format')
    if explicit_format is not None and explicit_format not in ('auto', 'mpm.native.npz', 'mpm.native.vtu'):
        raise ValueError('未知的结果来源格式。')
    current = _current_display_source(root, client, manifest, current=displayed)
    inherit = (current and (not args.get('dataset_id') or args['dataset_id'] == current['dataset_id'])
               and (explicit_format is None or explicit_format == current.get('source_format')))
    view_options = {}
    if target_context.get('manifest_revision'):
        view_options['manifest_revision'] = target_context['manifest_revision']
    if inherit and current.get('source_format'):
        view_options['source_format'] = current['source_format']
    if explicit_format is not None: view_options['source_format'] = explicit_format
    if 'color_range' in args: view_options['color_range'] = args['color_range']
    if 'component' in args: view_options['component'] = args['component']
    elif inherit and current.get('field_id') == args['field']: view_options['component'] = current.get('component', 'magnitude')
    if inherit and not args.get('dataset_id'): args = dict(args, dataset_id=current['dataset_id'])
    if str(args.get('dataset_id', '')).startswith('vtu:'):
        if view_options.get('source_format') not in (None, 'auto', 'mpm.native.vtu'):
            raise ValueError('所选完整VTU数据集与请求的来源格式不一致。')
        from . import display_sources
        directory = root / '.particraft' / 'results' / native_results._hash(job_id)[:10] / manifest['revision'][:12] / 'dsi'
        options = display_sources.discover(client, manifest, directory, native_results._asset)
        candidate = next((item for item in options['sources'] if item['id'] == args['dataset_id']), None)
        phase = args.get('phase', 'all')
        if candidate is None or (phase != 'all' and phase != candidate['phase']):
            raise ValueError('完整VTU来源或公开PVD材料相不匹配；未替换数据。')
        frame = args.get('frame', 'last')
        frame = 0 if frame == 'first' else len(candidate['samples']) - 1 if frame == 'last' else frame
        if isinstance(frame, bool) or not isinstance(frame, int) or not 0 <= frame < len(candidate['samples']):
            raise ValueError('完整VTU帧序号越界。')
        sample = candidate['samples'][frame]
        result = _show_result(root, dict(dataset_id=candidate['id'], field_id=args['field'], frame_index=frame,
            sample_id=sample['id'], source_format='mpm.native.vtu',
            **{key: view_options[key] for key in ('component', 'color_range', 'manifest_revision') if key in view_options}), client, job_id, source, adapter)
        return {**result, 'selection': dict(dataset_id=candidate['id'], field_id=args['field'],
            frame_index=frame, sample_id=sample['id'], coordinates=sample['coordinates'], phase=phase,
            source_manifest_revision=manifest['revision'], source_kind=candidate['kind'], source_format='mpm.native.vtu')}
    spatial = [(dataset, [field for field in dataset.get('fields', [])
                         if field.get('association', {}).get('spatial')])
               for dataset in manifest.get('datasets', [])]
    spatial = [(dataset, fields) for dataset, fields in spatial if fields]
    options = [dict(dataset_id=dataset['id'], field_ids=[field['id'] for field in fields])
               for dataset, fields in spatial]
    candidates = [dataset for dataset, fields in spatial
                  if any(field['id'] == args['field'] for field in fields)
                  and (not args.get('dataset_id') or dataset['id'] == args['dataset_id'])]
    if not candidates:
        raise ValueError('当前结果没有该空间数据集/字段ID。可用选项：' + json.dumps(options, ensure_ascii=False))
    phase = args.get('phase', 'all')
    resolved, choices = [], []
    for dataset in candidates:
        count = dataset.get('sample_index', {}).get('count')
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise ValueError('结果数据集没有有效的完整帧数量。')
        ordered = native_results.samples(client, dataset)
        facts = _result_view_phase_facts(ordered, args['field'])
        choices.append(dict(dataset_id=dataset['id'], **facts))
        if phase == 'all' or (facts['unambiguous'] and phase in facts['phases']):
            resolved.append((dataset, ordered, facts))
    if len(resolved) != 1:
        raise ValueError('所选材料相不存在、证据不足或数据集不唯一；未替换材料或合并数据集。可用选项：'
                         + json.dumps(choices, ensure_ascii=False))
    dataset, ordered, facts = resolved[0]
    frame = args.get('frame', 'last')
    frame = 0 if frame == 'first' else len(ordered)-1 if frame == 'last' else frame
    if isinstance(frame, bool) or not isinstance(frame, int) or not 0 <= frame < len(ordered):
        raise ValueError('该时间帧不存在；序号从0开始，按完整样本索引选择。')
    sample = ordered[frame]
    if args['field'] not in sample.get('field_ids', []):
        raise ValueError('所选场在该真实样本中不存在；未换场或补零。可用字段：'
                         + json.dumps(sample.get('field_ids', []), ensure_ascii=False))
    selected = dict(dataset_id=dataset['id'], field_id=args['field'], frame_index=frame,
                    sample_id=sample['id'], coordinates=sample['coordinates'], phase=phase,
                    phase_facts=facts, source_manifest_revision=manifest.get('revision'))
    if view_options.get('source_format'): selected['source_format'] = view_options['source_format']
    result = _show_result(root, dict(dataset_id=dataset['id'], field_id=args['field'],
                          frame_index=frame, sample_id=sample['id'], **view_options), client, job_id, source, adapter)
    display_source = result.get('display_source')
    if display_source:
        selected.update(requested_published_sample=dict(dataset_id=dataset['id'], sample_id=sample['id'],
                            coordinates=sample['coordinates']),
                        dataset_id=display_source['id'], sample_id=display_source['selected_sample_id'],
                        frame_index=display_source['selected_frame_index'], coordinates=display_source['selected_coordinates'],
                        source_kind=display_source['kind'], source_format='mpm.native.vtu')
    return {**result, 'selection': selected}


def _preview_receipt(root, validation_id):
    return preview_cache.receipt_path(root, validation_id)


def _view_links(identity, layers):
    labels = dict(grid='查看网格', particles='查看粒子')
    return [f'[{labels[layer]}](particraft-view:{identity}:{layer})' for layer in layers]


@contextmanager
def _preview_lock(receipt):
    # MCP, view links and validation may run in separate processes. Lock a
    # stable sibling, never the JSON file which is replaced on publication.
    with path_lock(receipt):
        receipt.parent.mkdir(parents=True, exist_ok=True)
        with receipt.with_suffix('.lock').open('a+b') as handle:
            handle.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            yield


def _preview_assets(root, state, record, directory):
    """Snapshot verified bytes without rewriting parameters or frozen assets."""
    from . import discretization
    sources = {}
    for asset in record['frozen_input']['assets']:
        aid, role, sha = asset['artifact_id'], asset['role'], asset['sha256']
        entry = (state.get('asset_sources') or {}).get(aid) or {}
        registered = (state.get('assets') or {}).get(aid) or {}
        suffix = Path(registered.get('display_name') or entry.get('path') or role).suffix.lower()
        if suffix not in ('.npz', '.stl', '.obj'):
            suffix = '.npz'
        target = directory / (uuid4().hex + suffix)
        candidates = []
        if entry.get('path') and entry.get('role', role) == role and entry.get('sha256', sha) == sha:
            candidates.append(Path(entry['path']))
        vid = record['frozen_input']['validation_id']
        candidates.append(root / '.solver-integration' / 'validations' / vid / 'assets' / (sha + suffix))
        for candidate in candidates:
            try:
                if (candidate.resolve().is_relative_to(root) and candidate.is_file()
                        and discretization._copy_and_sha256(candidate, target) == sha):
                    break
            except OSError:
                continue
        else:
            try:
                if not state.get('workspace_id'):
                    raise ValueError('缺少冻结资产工作区。')
                client, _ = _client(root)
                client.download_artifact(aid, target, sha)
                if discretization._file_sha256(target) != sha:
                    raise ValueError('资产摘要不符。')
            except Exception as exc:
                raise ValueError(f'无法核实冻结资产 {role}，请重新校验；未改变当前视图。') from exc
        sources[aid] = dict(asset, path=str(target))
    return sources


def _build_frozen_view(root, state, record, data, binding, staging):
    from . import input_preview
    vid = binding['validation_id']
    frozen = record['frozen_input']
    notices = preview_cache.frozen_seed_warnings(frozen, data)
    built = input_preview.build(
        root, data['parameters'], validation_id=vid, input_path=record['input_path'],
        solver_id=UNIFIED_SOLVER_ID, grid_axes=data.get('grid_axes_m'),
        asset_sources=_preview_assets(root, state, record, staging),
        document_assets=frozen['assets'], preview_binding=binding, output=staging / 'result',
        validation_warnings=notices, cad_diagnostics=frozen.get('cad_diagnostics'),
    )
    if built is None:
        raise ValueError('无法从冻结输入生成预览，请重新校验；未改变当前视图。')
    staged, manifest = built
    if staged != staging / 'result' / 'manifest.json' or json.loads(staged.read_bytes()) != manifest:
        raise ValueError(preview_cache.INVALID)
    preview_cache.verify_result(staged, manifest, binding)
    particles = manifest.get('particles') or {}
    count = particles.get('count', 0)
    layers = ['grid'] + (['particles'] if count else [])
    path = root / 'discretization' / ('input-' + uuid4().hex) / 'manifest.json'
    view = dict(ok=True, validation_id=vid, deferred=False, layers=layers, view_links=_view_links('validation-' + vid, layers),
                bounds_m=data.get('domain_bounds_m') or input_preview.domain(data['parameters']),
                cells=manifest['grid']['cell_count'], particles=count, has_particles=bool(count),
                manifest_path=path.relative_to(root).as_posix(),
                manifest_sha256=hashlib.sha256(staged.read_bytes()).hexdigest(),
                preview_algorithm_version=preview_cache.ALGORITHM_VERSION, preview_binding=binding,
                preview_result_sha256=manifest['preview_result_sha256'])
    local_warnings = [item for item in manifest.get('warnings', []) if isinstance(item, str)]
    if local_warnings:
        view['preview_warnings'] = local_warnings
    if manifest.get('cad_diagnostics'):
        view['cad_diagnostics'] = manifest['cad_diagnostics']
    if notices:
        view['warnings'] = notices
    if manifest.get('boundary_ports'):
        view['boundary_ports'] = manifest['boundary_ports']
    if manifest['source'].get('particles_omitted'):
        view.update(particles_omitted=True, omitted_phases=manifest['source']['omitted_phases'])
    if particles.get('phase_sets'):
        view['phase_counts'] = {item['phase']: item['count'] for item in particles['phase_sets']}
        if particles.get('seed_counts'):
            view['seed_counts'] = particles['seed_counts']
    view['receipt_sha256'] = preview_cache.digest(view)
    # A validation can be replaced while an expensive grid is being generated.
    latest = _load(root)
    current = latest.get('validations', {}).get(vid)
    if preview_cache.frozen_source(root, vid, current, workspace_id=latest.get('workspace_id'))[1] != binding:
        raise ValueError(preview_cache.INVALID)
    return view, staged.parent, path.parent


def _check_preview_job(root, state, job_id, binding):
    job = state.get('jobs', {}).get(job_id) or {}
    vid = binding['validation_id']
    if (job.get('validation_id') != vid or job.get('job_id', job_id) != job_id
            or job.get('workspace_id', state.get('workspace_id')) != state.get('workspace_id')
            or job.get('input_digest', binding['input_digest']) != binding['input_digest']):
        raise ValueError(preview_cache.INVALID)
    stamp = job.get('engineering_snapshot_sha256')
    if stamp:
        saved = engineering._read(engineering._base(root) / 'jobs' / (engineering._identifier(job_id) + '.json'))
        snapshot = dict(saved.get('snapshot') or {})
        if (saved.get('job_id') != job_id or saved.get('validation_id') != vid
                or snapshot.get('validation_id') != vid or snapshot.pop('snapshot_sha256', None) != stamp
                or (binding.get('envelope_sha256') and snapshot.get('input_sha256')
                    and snapshot['input_sha256'] != binding['envelope_sha256'])
                or preview_cache.digest(snapshot) != stamp):
            raise ValueError(preview_cache.INVALID)


def _frozen_view(root, validation_id, *, show=False, layers=None, job_id=None):
    from . import discretization
    root = root.resolve()
    receipt = _preview_receipt(root, validation_id)
    with _preview_lock(receipt), ExitStack() as resources:
        state = _load(root)
        record = state.get('validations', {}).get(validation_id)
        data, binding = preview_cache.frozen_source(root, validation_id, record, workspace_id=state.get('workspace_id'))
        if binding['solver_id'] != UNIFIED_SOLVER_ID:
            raise ValueError(preview_cache.INVALID)
        if job_id:
            _check_preview_job(root, state, job_id, binding)
        previous = receipt.read_bytes() if receipt.is_file() else None
        try:
            view = json.loads(previous)
            preview_cache.committed(root, view, binding)
            rebuilt = False
        except preview_cache.CACHE_ERRORS:
            folder = contained(root, 'discretization')
            folder.mkdir(exist_ok=True)
            temp = resources.enter_context(TemporaryDirectory(prefix='.preview-', dir=folder))
            view, staged, final = _build_frozen_view(root, state, record, data, binding, Path(temp))
            if job_id:
                _check_preview_job(root, _load(root), job_id, binding)
            staged.rename(final)
            try:
                atomic_json(receipt, view)
            except Exception:
                final.rename(staged)
                raise
            rebuilt = True
        if not show:
            return view
        requested = layers or dict(geometry=True, grid=True, particles=view['has_particles'])
        try:
            shown = discretization.show(root, dict(manifest_path=view['manifest_path']), layers=requested)
            if not shown.get('ok'):
                raise ValueError(shown.get('error') or shown.get('summary') or '无法显示输入预览。')
        except Exception:
            if rebuilt:
                if previous is None:
                    receipt.unlink(missing_ok=True)
                else:
                    atomic_bytes(receipt, previous)
                final.rename(staged)
            raise
        messages = [*view.get('preview_warnings', []), *(item['message'] for item in view.get('warnings', []))]
        result = dict(view, displayed=True, summary=' '.join([shown.get('summary') or '', *messages]).strip())
        if shown.get('view_request'):
            result['view_request'] = shown['view_request']
        return result


def _register_input_view(root, validation_id, solver_id):
    from . import input_preview, native_geometry
    if solver_id == UNIFIED_SOLVER_ID:
        view = _frozen_view(root, validation_id)
        bounds = view['bounds_m']
        state = _load(root)
        record = state['validations'][validation_id]
        data, current = preview_cache.frozen_source(root, validation_id, record, workspace_id=state.get('workspace_id'))
        if current != view['preview_binding']:
            raise ValueError(preview_cache.INVALID)
        parameters = data['parameters']
    else:
        record = _load(root)['validations'][validation_id]
        data = read_json_resilient(Path(record.get('effective_parameters_path') or record['input_path']), strict=True)
        parameters = data.get('parameters') or data['document']['parameters']
        bounds = data.get('domain_bounds_m') or input_preview.domain(parameters)
        layers = ['grid'] if data.get('grid_axes_m') else list(input_preview.supported_layers(parameters, solver_id))
        view = dict(validation_id=validation_id, bounds_m=bounds, layers=layers, deferred=True,
                    view_links=_view_links('validation-' + validation_id, layers))
    flat_bounds = None
    if isinstance(bounds, list) and len(bounds) == 2 and all(isinstance(pt, list) and len(pt) == 3 for pt in bounds):
        flat_bounds = [*bounds[0], *bounds[1]]
    elif isinstance(bounds, list) and len(bounds) == 6:
        flat_bounds = list(bounds)
    port_cls = classify_fluid_boundary_ports(parameters, flat_bounds)
    ports_for_domain = view.get('boundary_ports', port_cls['ports'])
    if solver_id != UNIFIED_SOLVER_ID:
        if ports_for_domain:
            view['boundary_ports'] = ports_for_domain
        atomic_json(_preview_receipt(root, validation_id), view)
    domain_receipt = dict(
        validation_id=validation_id,
        bounds_m=bounds,
        outlet_planes=port_cls['full_outlet_planes'],
        **({'window_outlet_planes': port_cls['window_outlet_planes']} if port_cls['window_outlet_planes'] else {}),
        **({'boundary_ports': ports_for_domain} if ports_for_domain else {}),
    )
    atomic_json(native_geometry.provider_paths(root, 'native') / 'solver-domain.json', domain_receipt)
    return view


def _show_input_preview(root, args, *, show=True):
    state = _load(root)
    validation_id = args.get('validation_id')
    if validation_id == 'current':
        validation_id = state.get('validation_id')
    job_id = args.get('job_id')
    if job_id:
        if job_id == 'current':
            job_id = state.get('job_id')
        linked = (state.get('jobs', {}).get(job_id) or {}).get('validation_id')
        if not linked or (validation_id and validation_id != linked):
            raise ValueError('找不到与该作业匹配的已校验输入；未改变当前视图。')
        validation_id = linked
    validation_id = validation_id or state.get('validation_id')
    record = state.get('validations', {}).get(validation_id or '')
    if not record:
        raise ValueError('找不到本对话中对应的已校验求解输入。')
    frozen = record.get('frozen_input')
    if any((item or {}).get('id') == UNIFIED_SOLVER_ID for item in (record.get('solver'), (frozen or {}).get('solver'))):
        return _frozen_view(root, validation_id, show=show, layers=args.get('layers'), job_id=job_id)

    # Older independent adapters have their own deferred geometry pipeline.
    receipt = _preview_receipt(root, validation_id)
    envelope = read_json_resilient(Path(record['input_path']), strict=True)
    if (envelope.get('solver') or {}).get('id') == UNIFIED_SOLVER_ID:
        return _frozen_view(root, validation_id, show=show, layers=args.get('layers'), job_id=job_id)
    if frozen:
        actual = hashlib.sha256(json.dumps(envelope['document'], ensure_ascii=False, sort_keys=True,
            separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest()
        if actual != frozen['document_sha256']:
            raise ValueError('已校验输入文件与冻结摘要不同，请重新校验；未改变当前视图。')
    parameters = envelope['document']['parameters']
    grid_axes = None
    if record.get('effective_parameters_path'):
        content = Path(record['effective_parameters_path']).read_bytes()
        expected = (frozen or {}).get('effective_parameters') or {}
        if not expected.get('sha256') or hashlib.sha256(content).hexdigest() != expected['sha256']:
            raise ValueError('有效参数资产与冻结摘要不同，请重新校验；未改变当前视图。')
        effective = json.loads(content)
        parameters = effective['parameters']
        grid_axes = effective.get('grid_axes_m')
    if frozen and frozen.get('assets') and not grid_axes:
        client, _ = _client(root)
        parameters = json.loads(json.dumps(parameters))
        for body in parameters.get('contact', {}).get('bodies', []):
            geometry = body.get('geometry', {})
            if geometry.get('shape') != 'mesh':
                continue
            matches = [asset for asset in frozen['assets']
                       if asset['role'].rsplit('.', 1)[0] == 'contact.geometry.' + body.get('name', '')]
            if len(matches) != 1:
                raise ValueError('冻结输入没有唯一的几何资产来源；未改变当前视图。')
            asset = matches[0]
            suffix = asset['role'].rsplit('.', 1)[1]
            target = root / '.solver-integration' / 'validations' / validation_id / 'assets' / (asset['sha256'] + '.' + suffix)
            client.download_artifact(asset['artifact_id'], target, asset['sha256'])
            geometry['file'] = target.relative_to(root).as_posix()

    solver_id = (record.get('solver') or envelope.get('solver') or {}).get('id')
    preview = _input_preview(root, parameters, validation_id, record['input_path'], solver_id=solver_id,
                             show=show, grid_axes=grid_axes, layers=args.get('layers'))
    summary = preview.get('error')
    if preview.get('ok'):
        links = _view_links('validation-' + validation_id, ['grid'] + (['particles'] if preview['particles'] else []))
        preview = {**preview, 'view_links': links, 'deferred': False}
        atomic_json(receipt, {**preview, 'validation_id': validation_id})
        if record.get('analysis_id'):
            engineering.attach_validation_preview(root, validation_id, record['analysis_id'],
                                                  preview['manifest_path'], engineering._document(root))
        summary = '已生成并显示求解输入预览。' if preview.get('displayed') else '已生成求解输入预览。'
        if preview.get('display_error'):
            summary += '视图未打开：' + preview['display_error']
        if preview.get('preview_warnings'):
            summary += ' '.join(preview['preview_warnings'])
    return dict(preview, validation_id=validation_id, summary=summary)


def _deep_merge_dict(base: dict, override: dict) -> dict:
    merged = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge_dict(merged[k], v)
        else:
            merged[k] = v
    return merged


def _normalize_solid_material(raw_mat: object) -> dict:
    src = dict(raw_mat) if isinstance(raw_mat, dict) else {}
    top_alias_map = {
        'E': 'E_pa',
        'youngs_modulus': 'E_pa',
        'youngs_modulus_pa': 'E_pa',
        'elastic_modulus': 'E_pa',
        'elastic_modulus_pa': 'E_pa',
        'poissons_ratio': 'nu',
        'poisson_ratio': 'nu',
        'poisson': 'nu',
        'density': 'density_kg_m3',
        'rho': 'density_kg_m3',
        'rho_kg_m3': 'density_kg_m3',
    }
    plasticity_alias_map = {
        'phi_deg': 'phi_deg',
        'friction_angle': 'phi_deg',
        'friction_angle_deg': 'phi_deg',
        'friction_deg': 'phi_deg',
        'mc_phi_deg': 'phi_deg',
        'psi_deg': 'psi_deg',
        'dilation_angle': 'psi_deg',
        'dilation_angle_deg': 'psi_deg',
        'dilation_deg': 'psi_deg',
        'mc_psi_deg': 'psi_deg',
        'cohesion_pa': 'cohesion_pa',
        'cohesion': 'cohesion_pa',
        'mc_cohesion': 'cohesion_pa',
        'c_pa': 'cohesion_pa',
        'tensile_strength_pa': 'tensile_strength_pa',
        'tensile_strength': 'tensile_strength_pa',
        'mc_tensile_strength': 'tensile_strength_pa',
    }
    model_alias_map = {
        'mc': 'mohr_coulomb',
        'mohr-coulomb': 'mohr_coulomb',
        'dp': 'drucker_prager',
        'drucker-prager': 'drucker_prager',
        'elastic': 'linear_elastic',
        'neohookean': 'neo_hookean',
        'neo-hookean': 'neo_hookean',
        'von_mises': 'j2',
        'von-mises': 'j2',
    }

    raw_model = src.get('model')
    if isinstance(raw_model, str) and raw_model.strip():
        norm_key = raw_model.strip().lower()
        model_name = model_alias_map.get(norm_key, norm_key)
    elif 'drucker_prager' in src or 'dp' in src:
        model_name = 'drucker_prager'
    elif 'mohr_coulomb' in src or 'mc' in src or any(k in plasticity_alias_map for k in src):
        model_name = 'mohr_coulomb'
    elif isinstance(src.get('custom'), dict):
        model_name = 'custom'
    else:
        model_name = 'linear_elastic'

    out: dict = {'model': model_name}
    for k, v in src.items():
        if k in ('model', 'mc', 'dp', 'mohr_coulomb', 'drucker_prager') or k in plasticity_alias_map:
            continue
        canon = top_alias_map.get(k, k)
        if canon not in out or k == canon:
            out[canon] = v

    out.setdefault('density_kg_m3', 2000.0)
    if model_name in ('linear_elastic', 'neo_hookean', 'mohr_coulomb', 'drucker_prager', 'j2'):
        out.setdefault('E_pa', 3.0e7)
        out.setdefault('nu', 0.3)

    if model_name in ('mohr_coulomb', 'drucker_prager'):
        sub_dict: dict = {}
        for k, v in src.items():
            if k in plasticity_alias_map:
                canon_p = plasticity_alias_map[k]
                if canon_p not in sub_dict or k == canon_p:
                    sub_dict[canon_p] = v
        short_sub_key = 'mc' if model_name == 'mohr_coulomb' else 'dp'
        for nested_src in (src.get(short_sub_key), src.get(model_name)):
            if isinstance(nested_src, dict):
                for nk, nv in nested_src.items():
                    canon_nk = plasticity_alias_map.get(nk, nk)
                    sub_dict[canon_nk] = nv
        sub_dict.setdefault('phi_deg', 30.0)
        sub_dict.setdefault('cohesion_pa', 0.0)
        out[model_name] = sub_dict
    elif isinstance(src.get(model_name), dict):
        out[model_name] = dict(src[model_name])

    return out


def _normalize_particles_per_axis(raw_val: object, field_name: str = 'particles_per_axis') -> list[int]:
    if raw_val is None:
        return [2, 2, 2]
    if isinstance(raw_val, bool):
        raise ValueError(f'{field_name} 必须是 1..8 的正整数或三元正整数数组：{raw_val!r}')
    if isinstance(raw_val, int) or (isinstance(raw_val, float) and raw_val.is_integer()):
        k = int(raw_val)
        if k < 1 or k > 8:
            raise ValueError(f'{field_name} 超出允许范围 [1, 8]：{raw_val!r}')
        return [k, k, k]
    if isinstance(raw_val, (list, tuple)) and len(raw_val) == 3:
        vec: list[int] = []
        for idx, elem in enumerate(raw_val):
            if isinstance(elem, bool) or not (isinstance(elem, int) or (isinstance(elem, float) and elem.is_integer())):
                raise ValueError(f'{field_name}[{idx}] 必须是 1..8 的正整数：{elem!r}')
            iv = int(elem)
            if iv < 1 or iv > 8:
                raise ValueError(f'{field_name}[{idx}] 超出允许范围 [1, 8]：{elem!r}')
            vec.append(iv)
        return vec
    raise ValueError(f'{field_name} 必须是 1..8 的正整数或长度为 3 的正整数数组：{raw_val!r}')


def _union_grid_guides(guides: list[dict]) -> dict:
    """Keep automatic grid bounds large enough for every prepared CAD part."""
    merged = dict(guides[-1])
    for key in ('recommended_octree_grid', 'recommended_uniform_grid'):
        grids = [guide[key] for guide in guides if isinstance(guide.get(key), dict)
                 and all(field in guide[key] for field in ('origin_m', 'lengths_m', 'cells'))]
        if len(grids) < 2:
            if grids:
                merged[key] = grids[0]
            continue
        origin = [min(grid['origin_m'][i] for grid in grids) for i in range(3)]
        upper = [max(grid['origin_m'][i] + grid['lengths_m'][i] for grid in grids) for i in range(3)]
        lengths = [hi - lo for hi, lo in zip(upper, origin)]
        chosen = grids[-1]
        spacing = [length / count for length, count in zip(chosen['lengths_m'], chosen['cells'])]
        cells = [max(1, math.ceil(length / step)) for length, step in zip(lengths, spacing)]
        merged[key] = {**chosen, 'origin_m': origin, 'lengths_m': lengths, 'cells': cells}
    return merged


def _clamp_octree_level_value(val, max_level: int):
    if isinstance(val, int) and not isinstance(val, bool):
        return max(1, min(val, max_level))
    return val


def _clamp_octree_region_list(regions: list, max_level: int) -> list:
    out = []
    for item in regions:
        if isinstance(item, dict):
            copied = copy.deepcopy(item)
            if 'level' in copied:
                copied['level'] = _clamp_octree_level_value(copied['level'], max_level)
            out.append(copied)
        else:
            out.append(copy.deepcopy(item))
    return out


def _clamp_octree_contact_bands(bands: list, max_level: int) -> list:
    by_level: dict[int, dict] = {}
    passthrough: list = []
    for band in bands:
        if not isinstance(band, dict):
            passthrough.append(copy.deepcopy(band))
            continue
        copied = copy.deepcopy(band)
        raw_lvl = copied.get('level')
        if not (isinstance(raw_lvl, int) and not isinstance(raw_lvl, bool)):
            passthrough.append(copied)
            continue
        clamped_lvl = max(1, min(raw_lvl, max_level))
        copied['level'] = clamped_lvl
        prev = by_level.get(clamped_lvl)
        if prev is None:
            by_level[clamped_lvl] = copied
        else:
            prev_dist = prev.get('distance_m')
            cur_dist = copied.get('distance_m')
            if isinstance(cur_dist, (int, float)) and not isinstance(cur_dist, bool):
                if not (isinstance(prev_dist, (int, float)) and not isinstance(prev_dist, bool)) or float(cur_dist) > float(prev_dist):
                    by_level[clamped_lvl] = copied
    ordered = [by_level[lvl] for lvl in sorted(by_level)]
    return ordered + passthrough


def _clamp_inherited_octree_levels(base_oct: dict, max_level: int, explicit_keys: set[str]) -> None:
    """Clamp or strip guide-inherited octree refinement levels so downgrading max_level stays valid."""
    if max_level <= 0:
        for key in ('adapt', 'refinement', 'particle_refinement'):
            if key not in explicit_keys:
                base_oct.pop(key, None)
        return

    if 'refinement' not in explicit_keys and isinstance(base_oct.get('refinement'), list):
        base_oct['refinement'] = _clamp_octree_region_list(base_oct['refinement'], max_level)
    if 'particle_refinement' not in explicit_keys and isinstance(base_oct.get('particle_refinement'), list):
        base_oct['particle_refinement'] = _clamp_octree_region_list(base_oct['particle_refinement'], max_level)
    if 'adapt' not in explicit_keys and isinstance(base_oct.get('adapt'), dict):
        adapt = copy.deepcopy(base_oct['adapt'])
        if isinstance(adapt.get('refinement'), list):
            adapt['refinement'] = _clamp_octree_region_list(adapt['refinement'], max_level)
        for surf_key in ('liquid_surface', 'surface'):
            surf = adapt.get(surf_key)
            if isinstance(surf, dict):
                if 'level' in surf:
                    surf['level'] = _clamp_octree_level_value(surf['level'], max_level)
                if 'steep_level' in surf:
                    surf['steep_level'] = _clamp_octree_level_value(surf['steep_level'], max_level)
                if (
                    isinstance(surf.get('level'), int) and not isinstance(surf.get('level'), bool)
                    and isinstance(surf.get('steep_level'), int) and not isinstance(surf.get('steep_level'), bool)
                    and surf['steep_level'] < surf['level']
                ):
                    surf['steep_level'] = surf['level']
        for zone_list_key in ('contact_zones', 'rigid_surfaces'):
            zones = adapt.get(zone_list_key)
            if isinstance(zones, list):
                for zone in zones:
                    if isinstance(zone, dict):
                        if 'level' in zone:
                            zone['level'] = _clamp_octree_level_value(zone['level'], max_level)
                        if isinstance(zone.get('bands'), list):
                            zone['bands'] = _clamp_octree_contact_bands(zone['bands'], max_level)
        for single_key in ('rigid_surface', 'rigid_tip', 'solid_particles'):
            entry = adapt.get(single_key)
            if isinstance(entry, dict):
                if 'level' in entry:
                    entry['level'] = _clamp_octree_level_value(entry['level'], max_level)
                if isinstance(entry.get('bands'), list):
                    entry['bands'] = _clamp_octree_contact_bands(entry['bands'], max_level)
            elif isinstance(entry, list):
                for item in entry:
                    if isinstance(item, dict):
                        if 'level' in item:
                            item['level'] = _clamp_octree_level_value(item['level'], max_level)
                        if isinstance(item.get('bands'), list):
                            item['bands'] = _clamp_octree_contact_bands(item['bands'], max_level)
        base_oct['adapt'] = adapt


def _compose_grid_from_guide(grid_mode: str, last_guide: dict, grid_override: dict | None) -> dict:
    oct_guide = last_guide.get('recommended_octree_grid')
    uni_guide = last_guide.get('recommended_uniform_grid')
    ref_box = uni_guide if isinstance(uni_guide, dict) else (oct_guide if isinstance(oct_guide, dict) else {})

    if grid_mode == 'orthogonal':
        ov = grid_override if isinstance(grid_override, dict) else {}
        origin = ov.get('origin_m') if isinstance(ov.get('origin_m'), (list, tuple)) and len(ov['origin_m']) == 3 else ref_box.get('origin_m', [0.0, 0.0, 0.0])
        lengths = ov.get('lengths_m') if isinstance(ov.get('lengths_m'), (list, tuple)) and len(ov['lengths_m']) == 3 else ref_box.get('lengths_m', [1.0, 1.0, 1.0])
        cells = ov.get('cells') if isinstance(ov.get('cells'), (list, tuple)) and len(ov['cells']) == 3 else ref_box.get('cells', [8, 8, 8])
        axes_m: dict[str, list[float]] = {}
        for axis_name, o_raw, l_raw, n_raw in zip(('x', 'y', 'z'), origin, lengths, cells):
            n_cells = max(1, int(n_raw))
            o_val = float(o_raw)
            l_val = max(1.0e-6, float(l_raw))
            axes_m[axis_name] = [round(o_val + (l_val * step_i) / n_cells, 12) for step_i in range(n_cells + 1)]
        # Box fields are shorthand for generating missing axes. Keep explicit
        # coordinates and unknown keys intact for normal validation.
        explicit = {k: v for k, v in ov.items() if k not in ('kind', 'origin_m', 'lengths_m', 'cells')}
        return _deep_merge_dict({'kind': 'orthogonal', 'axes_m': axes_m}, explicit)

    if grid_mode == 'uniform':
        base_grid = copy.deepcopy(ref_box)
        for invalid_uni_key in ('max_level', 'adapt', 'refinement', 'particle_refinement', 'cut_cell_seeding', 'axes_m'):
            base_grid.pop(invalid_uni_key, None)
        base_grid = _deep_merge_dict(base_grid, grid_override or {})
        base_grid['kind'] = 'uniform'
        return base_grid

    base_oct = copy.deepcopy(oct_guide) if isinstance(oct_guide, dict) else copy.deepcopy(ref_box)
    explicit_keys: set[str] = set()
    if isinstance(grid_override, dict):
        explicit_keys = set(grid_override.keys())
        if 'axes_m' in grid_override:
            # Only discard suggested coordinates. Never resolve conflicting user input by guessing.
            for field in ('cells', 'lengths_m', 'origin_m'):
                if field in grid_override:
                    raise ValueError(f'八叉树根网格 grid.axes_m 与 grid.{field} 不能同时指定。')
                base_oct.pop(field, None)
            _cad_particle_grid(grid_override)
        # Do not leak guide-synthesized adapt/refinement when user explicitly sets max_level<=0 or custom adapt/refinement.
        if (
            (isinstance(grid_override.get('max_level'), int) and not isinstance(grid_override.get('max_level'), bool) and grid_override['max_level'] <= 0)
            or 'adapt' in grid_override
            or 'refinement' in grid_override or 'particle_refinement' in grid_override
        ):
            base_oct.pop('adapt', None)
            base_oct.pop('refinement', None)
            if isinstance(grid_override.get('max_level'), int) and not isinstance(grid_override.get('max_level'), bool) and grid_override['max_level'] <= 0:
                base_oct.pop('particle_refinement', None)
        base_oct = _deep_merge_dict(base_oct, grid_override)
    base_oct['kind'] = 'octree'
    if isinstance(base_oct.get('max_level'), int) and not isinstance(base_oct.get('max_level'), bool):
        _clamp_inherited_octree_levels(base_oct, base_oct['max_level'], explicit_keys)
    return base_oct


def _cad_grid_bounds(grid: dict) -> list | None:
    """World-space bounds of the final grid. Leave malformed inputs to solver validation."""
    if not isinstance(grid, dict):
        return None
    if grid.get('kind') in ('orthogonal', 'rectilinear') or 'axes_m' in grid:
        axes = grid.get('axes_m')
        if not isinstance(axes, dict) or any(
            not isinstance(axes.get(a), (list, tuple)) or len(axes[a]) < 2 for a in 'xyz'
        ):
            return None
        return [axes[a][end] for end in (0, -1) for a in 'xyz']
    origin, lengths = grid.get('origin_m'), grid.get('lengths_m')
    if not all(isinstance(v, (list, tuple)) and len(v) == 3 and
               all(type(x) in (int, float) for x in v) for v in (origin, lengths)):
        return None
    return [*origin, *(o + length for o, length in zip(origin, lengths))]


def _cad_particle_grid(grid):
    if isinstance(grid, dict) and 'axes_m' in grid:
        axes = grid['axes_m']
        if isinstance(axes, dict) and set(axes) == set('xyz') and all(
            isinstance(axes.get(a), list) and len(axes[a]) >= 2
            and all(type(x) in (int, float) and math.isfinite(x) for x in axes[a])
            and all(x < y for x, y in zip(axes[a], axes[a][1:])) for a in 'xyz'
        ):
            base = {'axes_m': axes}
        else:
            raise ValueError('请为 grid.axes_m 的 x、y、z 分别指定严格递增的有限坐标。')
    else:
        box = _cad_grid_bounds(grid)
        cells = grid.get('cells') if isinstance(grid, dict) else None
        if (not box or not all(math.isfinite(x) for x in box) or any(a >= b for a, b in zip(box[:3], box[3:]))
                or not isinstance(cells, (list, tuple)) or len(cells) != 3
                or any(type(n) is not int or n <= 0 for n in cells)):
            raise ValueError('请核对 grid.origin_m、正长度 grid.lengths_m 及三轴正整数格数 grid.cells。')
        base = {k: grid[k] for k in ('origin_m', 'lengths_m', 'cells')}

    if isinstance(grid, dict) and grid.get('kind') == 'octree':
        raw_ml = grid.get('max_level', 0)
        max_level = int(raw_ml) if isinstance(raw_ml, int) and not isinstance(raw_ml, bool) else 0
        part_ref = grid.get('particle_refinement')
        static_ref = grid.get('refinement')
        has_part_ref = isinstance(part_ref, list) and len(part_ref) > 0
        has_static_ref = isinstance(static_ref, list) and len(static_ref) > 0
        if max_level >= 1 and (has_part_ref or has_static_ref):
            base['kind'] = 'octree'
            base['max_level'] = max_level
            if has_part_ref:
                base['particle_refinement'] = copy.deepcopy(part_ref)
            if has_static_ref:
                base['refinement'] = copy.deepcopy(static_ref)
    return base


def _cad_seed_issues(parameters: dict, prepared_records: dict) -> list[dict]:
    """Only reject a proven lack of volume overlap for an active CAD seed."""
    def valid_box(box):
        return (isinstance(box, (list, tuple)) and len(box) == 6
                and all(type(x) in (int, float) and math.isfinite(x) for x in box)
                and all(lo < hi for lo, hi in zip(box[:3], box[3:])))

    grid = parameters['grid']
    domain = _cad_grid_bounds(grid)
    if not valid_box(domain):
        return []
    issues = []
    for rec in prepared_records.values():
        if rec['role'] == 'rigid':
            continue
        phase = parameters.get('fluid' if rec['role'] == 'fluid' else 'mpm')
        if not isinstance(phase, dict):
            continue
        seeds = phase.get('regions', [phase.get('initial')])
        if not isinstance(seeds, list):
            continue
        prep = rec['prepared']
        if prep.get('representation') == 'analytic':
            bounds = prep['analytic']['bounds_m']
            identity = {'kind': 'box', 'bounds_m': bounds}
        else:
            bounds = prep.get('world_bounds_m')
            identity = {'kind': 'distribution', 'file': f"asset:{rec['role_tag']}"}
        # Overrides can replace a region, switch to an empty phase, or use a different asset.
        if not valid_box(bounds) or not any(
            isinstance(seed, dict) and 'shape' not in seed and 'geometry' not in seed
            and all(seed.get(k) == v for k, v in identity.items()) for seed in seeds
        ):
            continue
        axes = [a for i, a in enumerate('xyz')
                if bounds[i+3] <= domain[i] or domain[i+3] <= bounds[i]]
        if axes:
            field = 'axes_m' if 'axes_m' in grid else 'origin_m'
            hint = ('请核对 grid.axes_m 的首末坐标。' if field == 'axes_m' else
                    '请显式指定 grid.origin_m 并核对 grid.lengths_m，省略原点时会沿用推荐值。')
            issues.append(dict(
                code='CAD_SEED_OUTSIDE_GRID', severity='error', part_id=rec['part_id'],
                pointer=f'/document/parameters/grid/{field}', axes=axes,
                grid_bounds_m=domain, seed_bounds_m=bounds,
                message=f"部件 {rec['part_id']} 的初始播种范围与网格在 {', '.join(axes)} 轴上相离或仅相切。",
                hint=hint + '网格和部件均使用世界坐标（米），各轴须有正长度交集。',
            ))
    return issues


def _normalize_geostatic_controls(raw_geo: dict, *, has_solid: bool, has_fluid: bool, time_cfg: dict | None) -> dict:
    geo = dict(raw_geo)
    if 'enabled' in geo:
        legacy_enabled = geo.pop('enabled')
        if 'enable' not in geo:
            geo['enable'] = bool(legacy_enabled)
    is_enabled = bool(geo.get('enable', False))
    if 'rebalance_steps' in geo:
        raw_steps = geo.pop('rebalance_steps')
        if is_enabled and has_solid and has_fluid and 'rebalance_time' not in geo:
            if not isinstance(raw_steps, bool) and isinstance(raw_steps, (int, float)) and float(raw_steps) > 0:
                dt_est = 1.0e-3
                if isinstance(time_cfg, dict) and isinstance(time_cfg.get('initial_dt_s'), (int, float)) and float(time_cfg['initial_dt_s']) > 0:
                    dt_est = float(time_cfg['initial_dt_s'])
                geo['rebalance_time'] = round(max(float(raw_steps) * dt_est, 1.0e-3), 6)
    if not has_solid or not is_enabled:
        if geo.get('rebalance_time'):
            geo.pop('rebalance_time', None)
        if geo.get('rebalance_min_time'):
            geo.pop('rebalance_min_time', None)
    return geo


def _normalize_fluid_material(raw_mat: object) -> dict:
    if raw_mat is not None and not isinstance(raw_mat, dict):
        raise ValueError('液相 material 必须是对象。')
    src = raw_mat or {}
    out: dict = {}
    alias_map = {
        'density': 'density_kg_m3',
        'rho': 'density_kg_m3',
        'rho_kg_m3': 'density_kg_m3',
        'viscosity': 'dynamic_viscosity_pa_s',
        'viscosity_pa_s': 'dynamic_viscosity_pa_s',
        'dynamic_viscosity': 'dynamic_viscosity_pa_s',
        'mu': 'dynamic_viscosity_pa_s',
        'bulk_modulus': 'bulk_modulus_pa',
        'K': 'bulk_modulus_pa',
        'K_pa': 'bulk_modulus_pa',
    }
    for k, v in src.items():
        canon = alias_map.get(k, k)
        if canon in out and out[canon] != v:
            raise ValueError(f'液相 material 的 {canon} 与其别名取值冲突。')
        out[canon] = v
    out.setdefault('model', 'custom' if isinstance(src.get('custom'), dict) else 'newtonian')
    out.setdefault('density_kg_m3', 1000.0)
    out.setdefault('dynamic_viscosity_pa_s', 1.0e-3)
    # An explicit bulk modulus enables water storage in the native coupling parser.
    return out


def _normalize_rigid_pose(raw_pose: object) -> dict | None:
    if raw_pose is None or raw_pose == {}:
        return None
    if not isinstance(raw_pose, dict):
        raise ValueError('initial_pose 必须是包含 translation_m 或 quaternion_wxyz 的对象。')
    pose: dict = {}
    for keys, size in [(('translation_m', 'position_m', 'offset_m'), 3),
                       (('quaternion_wxyz', 'rotation_quat_wxyz', 'quat_wxyz'), 4)]:
        present = [k for k in keys if k in raw_pose]
        if not present:
            continue
        values = raw_pose[present[0]]
        if (len(present) != 1 or not isinstance(values, (list, tuple)) or len(values) != size
                or any(type(x) not in (int, float) or not math.isfinite(x) for x in values)):
            raise ValueError(f'initial_pose.{keys[0]} 需要唯一的 {size} 元有限数值数组。')
        pose[keys[0]] = [float(x) for x in values]
    if len(pose) != len(raw_pose):
        raise ValueError('initial_pose 仅支持 translation_m 和 quaternion_wxyz，旋转中心为网格局部原点。')
    return pose


def _assembly_entries(records, *, omit=None):
    """Only use this composition's surfaces and guide inputs, never older exports."""
    fields = ('role', 'world_bounds_m', 'particle_count', 'particle_spacing_m', 'particles_per_axis',
              'excluded_rigid_particles', 'asset_path', 'sha256', 'initial_pose', 'mesh_frame')
    entries = []
    for record in records.values():
        if record is omit or record['prepared'].get('representation') == 'unsampled':
            continue
        prepared = record['prepared']
        entry = {key: prepared[key] for key in fields if key in prepared}
        entry.setdefault('particle_count', 0)
        if record['role'] == 'rigid':
            entries.extend(dict(entry, initial_pose=pose) for pose in record['poses'])
        else:
            entries.append(entry)
    return entries


def _resolve_active_cad_document(root: Path, requested_doc_id: str | None, requested_rev: int | None) -> tuple[str, int]:
    from . import precision_cad

    listed = precision_cad.invoke(root, 'list_precision_cad_documents', {})
    documents = listed.get('documents') if isinstance(listed, dict) else None
    if not isinstance(documents, list) or not documents:
        raise ValueError(
            '当前工作区尚未保存精确 CAD 模型；请先调用 create_precision_cad_model 或 run_project_python (particraft_cad.sdk) 建立并发布几何，再调用 compose_solver_case。'
        )
    chosen = None
    if requested_doc_id:
        chosen = next((d for d in documents if str(d.get('id')) == str(requested_doc_id)), None)
        if chosen is None:
            chosen = next((d for d in documents if str(d.get('label') or '') == str(requested_doc_id)), None)
        if chosen is None:
            raise ValueError(f'未在当前工作区找到精确 CAD 文档：{requested_doc_id}')
    else:
        chosen = documents[-1]
    doc_id = str(chosen['id'])
    rev = int(requested_rev) if requested_rev is not None else int(chosen['revision'])
    return doc_id, rev


def _compose_output(args: dict) -> dict:
    """Merge output options while treating frame count and interval as one choice."""
    overrides = args.get('overrides')
    output = {}
    cadence = {'frame_count', 'time_interval'}
    for path, options in (('output', args.get('output', {})),
                          ('overrides.output', overrides.get('output', {}) if isinstance(overrides, dict) else {})):
        if not isinstance(options, dict):
            raise ValueError(f'{path} 必须是对象。')
        if cadence.issubset(options):
            raise ValueError(f'{path}.frame_count 与 {path}.time_interval 互斥，请只指定帧数或时间间隔（秒）。')
        if not cadence.isdisjoint(options):
            for key in cadence:
                output.pop(key, None)
        output = _deep_merge_dict(output, options)
    if cadence.isdisjoint(output):
        output['frame_count'] = 25
    return output


def _has_nonzero_velocity(value: object) -> bool:
    if not isinstance(value, (list, tuple)):
        return isinstance(value, (str, dict))
    return any(not isinstance(v, (int, float)) or (math.isfinite(v) and v != 0)
               for v in value if v is not None and not isinstance(v, bool))


def _normalize_rigid_motion_and_pivot(
    raw_motion: object,
    part_spec: dict,
    part_init_vel: list | None,
    initial_pose: dict | None,
) -> tuple[dict, list[float] | None, bool]:
    motion = dict(raw_motion) if isinstance(raw_motion, dict) else {'kind': 'fixed'}
    motion.setdefault('kind', 'controller' if isinstance(motion.get('controller'), dict) else 'fixed')
    if motion.get('kind') in ('free_6dof', '6dof', 'free'):
        motion['kind'] = 'dynamic'

    for v_alias in ('linear_velocity_m_s', 'initial_velocity_m_s', 'initial_linear_velocity_m_s'):
        if v_alias in motion:
            raw_v = motion.pop(v_alias)
            if 'velocity_m_s' not in motion and raw_v is not None:
                motion['velocity_m_s'] = list(raw_v) if isinstance(raw_v, (list, tuple)) else raw_v
    for w_alias in ('initial_angular_velocity_rad_s', 'omega_rad_s'):
        if w_alias in motion:
            raw_w = motion.pop(w_alias)
            if 'angular_velocity_rad_s' not in motion and raw_w is not None:
                motion['angular_velocity_rad_s'] = list(raw_w) if isinstance(raw_w, (list, tuple)) else raw_w

    raw_pivot = None
    for p_key in ('rotation_center_m', 'pivot_m', 'center_m'):
        if p_key in motion:
            cand = motion.pop(p_key)
            if raw_pivot is None and cand is not None:
                raw_pivot = cand
    if raw_pivot is None:
        for p_key in ('rotation_center_m', 'pivot_m'):
            if part_spec.get(p_key) is not None:
                raw_pivot = part_spec[p_key]
                break

    pivot_world_m: list[float] | None = None
    if raw_pivot is not None:
        if (
            not isinstance(raw_pivot, (list, tuple))
            or len(raw_pivot) != 3
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in raw_pivot)
        ):
            raise ValueError('刚体旋转中心 pivot_m / rotation_center_m 须为 3 元有限数值数组（单位 m）。')
        pivot_world_m = [float(v) for v in raw_pivot]

    if 'inertia_diag_kg_m2' in motion:
        diag_inertia = motion.pop('inertia_diag_kg_m2')
        if 'inertia_kg_m2' not in motion:
            if isinstance(diag_inertia, (list, tuple)):
                motion['inertia_kg_m2'] = [float(x) for x in diag_inertia]
            else:
                motion['inertia_kg_m2'] = diag_inertia
    if 'mass' in motion:
        raw_mass = motion.pop('mass')
        if 'mass_kg' not in motion:
            motion['mass_kg'] = float(raw_mass)
    for rho_alias in ('density', 'rho', 'rho_kg_m3'):
        if rho_alias in motion:
            raw_rho = motion.pop(rho_alias)
            if 'density_kg_m3' not in motion:
                motion['density_kg_m3'] = float(raw_rho)
    if motion.get('kind') == 'dynamic' and 'mass_kg' not in motion and 'density_kg_m3' not in motion:
        raw_part_mat = part_spec.get('material')
        if isinstance(raw_part_mat, dict):
            for rho_k in ('density_kg_m3', 'density', 'rho', 'rho_kg_m3'):
                if raw_part_mat.get(rho_k) is not None:
                    motion['density_kg_m3'] = float(raw_part_mat[rho_k])
                    break
    if part_init_vel is not None and 'velocity_m_s' not in motion:
        motion['velocity_m_s'] = list(part_init_vel)
        if motion['kind'] == 'fixed':
            motion['kind'] = 'constant_velocity'
    if motion['kind'] == 'fixed' and _has_nonzero_velocity(motion.get('angular_velocity_rad_s')):
        motion['kind'] = 'constant_velocity'

    has_explicit_nonzero_translation = False
    if isinstance(initial_pose, dict) and 'translation_m' in initial_pose:
        t_val = initial_pose['translation_m']
        if isinstance(t_val, (list, tuple)) and len(t_val) == 3:
            has_explicit_nonzero_translation = any(abs(float(x)) > 1e-12 for x in t_val)

    recenter_to_centroid = (
        pivot_world_m is None
        and motion.get('kind') == 'constant_velocity'
        and _has_nonzero_velocity(motion.get('angular_velocity_rad_s'))
        and not has_explicit_nonzero_translation
    )
    return motion, pivot_world_m, recenter_to_centroid


def _format_inertia_kg_m2(unit_inertia_m5: object, density_eff: float) -> list[float] | None:
    import numpy as np

    if not math.isfinite(density_eff) or density_eff <= 0.0:
        return None
    arr = np.asarray(unit_inertia_m5, dtype=np.float64)
    if arr.shape != (3, 3) or not np.all(np.isfinite(arr)):
        return None
    inertia = 0.5 * (arr + arr.T) * float(density_eff)
    if float(np.linalg.eigvalsh(inertia)[0]) <= 0.0:
        return None
    trace_val = float(np.trace(inertia))
    off_diag = inertia - np.diag(np.diag(inertia))
    if trace_val > 0.0 and float(np.max(np.abs(off_diag))) <= 1e-10 * trace_val:
        return [float(inertia[0, 0]), float(inertia[1, 1]), float(inertia[2, 2])]
    return [float(v) for v in inertia.reshape(9)]


def _boundary_has_fluid_inlets(boundary: object) -> bool:
    if not isinstance(boundary, dict):
        return False
    inlets = boundary.get('inlets')
    if isinstance(inlets, list) and len(inlets) > 0:
        return True
    faces = boundary.get('faces')
    if isinstance(faces, list):
        for face in faces:
            if isinstance(face, dict) and str(face.get('kind') or '').strip().lower() == 'inlet':
                return True
    return False


class _PartPreparationError(ValueError):
    """StudioAdapter forwards code and details to both MCP representations."""


def _public_part_diagnostic(value):
    if isinstance(value, list):
        return [_public_part_diagnostic(item) for item in value]
    if isinstance(value, dict):
        return {key: _public_part_diagnostic(item) for key, item in value.items()
                if re.fullmatch(r'[\w.-]+', key)
                and not re.search(r'(?i)token|secret|password|authorization|cookie|(?:api|private|access)[_.-]?key|(?<![^\W_])auth(?![^\W_])|credential|parameters|arguments|headers|traceback', key)}
    if isinstance(value, str):
        # Preserve schema pointers, but never forward local filenames or credentials.
        if re.search(r'(?i)\\|:/|(?<!\w)/(?!parts/|grid/|properties/|\d+/)|bearer\s|\bsk-|(?:authorization|cookie|token|secret|password|(?:api|private|access)[_.-]?key|(?<![^\W_])auth(?![^\W_]))[\x22\x27\s]*[:=]', value):
            return '[已隐藏]'
        return sanitize_public_error_text(value)
    return value


def _check_part_preparation(root, index, part_id, result):
    if isinstance(result, dict) and result.get('ok'):
        return
    raw = result if isinstance(result, dict) else {}
    public = _public_part_diagnostic(sanitize_public_error_payload(raw, _in_error_context=True))
    nested = public.get('details')
    fields = {**(nested if isinstance(nested, dict) else {}), **public}
    guide = fields.get('discretization_guide')
    warnings = guide.get('warnings') if isinstance(guide, dict) else None
    issues = (fields.get('issues') or fields.get('errors') or fields.get('warnings') or warnings
              or (nested if isinstance(nested, list) else []))
    issues = issues if isinstance(issues, list) else [issues]
    first = next((item for item in issues if isinstance(item, dict)), {})
    part = _public_part_diagnostic(part_id)
    path = f'parts[{index}]'
    code = fields.get('code') or fields.get('error_code') or first.get('code') or 'CAD_PART_PREPARATION_FAILED'
    field = next((source[key] for source in (fields, first)
                  for key in ('field_path', 'field', 'path', 'pointer')
                  if source.get(key) and source[key] != '[已隐藏]'), path)
    if field == path and code == 'empty_discretization' and 'spacing_mm' in str(fields.get('summary')):
        field = f'{path}.spacing_mm'
    hint = (fields.get('next_step') or fields.get('hint') or fields.get('suggestion') or first.get('hint') or first.get('suggestion')
            or (fields.get('summary') if code == 'empty_discretization' else None)
            or f'核对 {path}.feature_ids 与当前 CAD 文档版本，检查该部件的几何范围和离散间距后重试。')

    def excerpt(value, limit=320):
        text = str(value)
        return text if len(text) <= limit else text[:limit//2] + '…' + text[-limit//2:]

    summary = excerpt(public.get('summary') or fields.get('message') or first.get('message') or code)
    error = _PartPreparationError(f'部件 {excerpt(part)} 几何/粒子资产导出失败：{summary}')
    error.code = excerpt(code, 100)
    error.details = dict(part_id=excerpt(part), part_path=path, field_path=excerpt(field), next_step=excerpt(hint))
    if issues:
        def sample(issue):
            if not isinstance(issue, dict):
                return excerpt(issue)
            return {k: excerpt(issue[k], 180) for k in ('code', 'field_path', 'field', 'path', 'message', 'hint', 'suggestion') if k in issue}
        examples = issues if len(issues) <= 2 else [issues[0], issues[-1]]
        error.details.update(issue_count=len(issues), issues=[sample(x) for x in examples])
    relative = f'.mpm-studio/diagnostics/part-{uuid4().hex}.json'
    try:
        atomic_json(contained(root, relative), dict(part_id=part, part_path=path, diagnostic=public))
    except (OSError, ValueError, TypeError):
        error.details['receipt_available'] = False
    else:
        error.details.update(details_path=relative, read_with='run_project_python')
    raise error


def _compose_child(parent, stage, index):
    from uuid import UUID, uuid5
    return {'operation_id': str(uuid5(UUID(parent), f'{stage}:{index}'))} if parent else {}


def _verified_registration(root, state, ref):
    from . import discretization
    aid = ref['artifact_id']
    value = state.get('assets', {}).get(aid, {})
    src = state.get('asset_sources', {}).get(aid, {})
    if (value.get('sha256') != ref['sha256'] or src.get('sha256') != ref['sha256']
            or src.get('role') != ref['role']
            or discretization._file_sha256(_input_file(root, src['path'])) != ref['sha256']):
        raise ValueError('operation_unknown：登记资产缺失或已变化，禁止自动重发。')


def _verify_composition(root, result, state):
    if not result.get('composed'):
        return
    path = _input_file(root, result['composed_case_path'])
    draft = state.get('cad_drafts', {}).get(str(path), {})
    raw = path.read_bytes()
    if (draft.get('input_sha256') != result['composed_input_sha256']
            or hashlib.sha256(raw).hexdigest() != draft['input_sha256']
            or draft.get('document_id') != result['document_id'] or draft.get('revision') != result['revision']
            or draft.get('assets') != result['assets']
            or json.loads(raw) != dict(parameters=result['parameters'], assets=result['assets'])):
        raise ValueError('operation_unknown：组装草案已变化。')
    for asset in result['assets']:
        if asset['artifact_id'] in state.get('asset_sources', {}):
            _verified_registration(root, state, asset)
        elif asset['artifact_id'] in draft.get('generated_ids', []):
            raise ValueError('operation_unknown：缺少组装资产登记。')
    if result.get('ok') and result.get('validation_id'):
        frozen = state.get('validations', {}).get(result['validation_id'], {}).get('frozen_input')
        if not frozen or frozen != result.get('frozen_input'):
            raise ValueError('operation_unknown：冻结校验不匹配。')


def _composition_replay(result, state):
    # The journal authenticates the original result. Selection belongs to this read only.
    vid = result.get('validation_id')
    if not (result.get('composed') and result.get('ok') and vid):
        return result
    current = state.get('validation_id')
    selected = vid == current
    if selected:
        status = '仍是当前校验'
        action = f'核对输入与授权后，可按当前校验提交或显式指定 validation_id={vid}。'
    else:
        status = '是历史校验，' + (f'当前校验为 {current}' if current else '当前无选中校验')
        action = (f'禁止省略 validation_id 或用 current 代指历史输入。请先用 show_solver_input_preview'
                  f' 核对 validation_id={vid}，仅在用户明确选择该历史输入并授权后，'
                  f'才可向 submit_solver_job 显式传入 validation_id={vid}。')
    caution = '请先检查 warnings 和 discretization_diagnostics。' if result.get('warnings') else ''
    return {**result, 'replayed': True, 'is_current_validation': selected,
            'current_validation_id': current, 'next_step': caution + action,
            'summary': f'重放组装回执，原 validation_id={vid} {status}。未切换输入，未提交计算。{caution}{action}'}


def _compose_request_digest(request):
    # Only normalize input parameters. Result, draft and operation ID hashes
    # remain byte-compatible with their existing verification paths.
    normalized = dict(request)
    normalized.setdefault('validate', True)
    counts = _normalize_particles_per_axis(request.get('particles_per_axis'))
    normalized['particles_per_axis'] = counts
    if type(request.get('spacing_mm')) is int:
        normalized['spacing_mm'] = float(request['spacing_mm'])
    if isinstance(request.get('parts'), list):
        parts = []
        for index, item in enumerate(request['parts']):
            if not isinstance(item, dict):
                raise ValueError(f'parts[{index}] 必须是对象。')
            part = dict(item)
            raw = item.get('particles_per_axis')
            part['particles_per_axis'] = counts if raw is None else _normalize_particles_per_axis(
                raw, f'parts[{index}].particles_per_axis')
            role = str(item.get('role') or '').strip().lower()
            if role in ('deformable', 'solid', 'fluid', 'water'):
                part.setdefault('spacing_mm', normalized.get('spacing_mm'))
                if type(part['spacing_mm']) is int:
                    part['spacing_mm'] = float(part['spacing_mm'])
                material = item.get('material')
                if material is None or isinstance(material, dict):
                    normalize = _normalize_fluid_material if role in ('fluid', 'water') else _normalize_solid_material
                    part['material'] = normalize(material)
                    if type(part['material'].get('density_kg_m3')) is int:
                        part['material']['density_kg_m3'] = float(part['material']['density_kg_m3'])
            parts.append(part)
        normalized['parts'] = parts
    return _compose_digest(normalized)


def _compose_solver_case(root: Path, args: dict, adapter=None, *, model=None) -> dict:
    overrides = args.get('overrides')
    for grid in (args.get('grid'), args.get('grid_override'), overrides.get('grid') if isinstance(overrides, dict) else None):
        if issue := _axes_error(grid):
            return issue
    if 'operation_id' not in args:
        return _compose_once(root, args, adapter, model=model)
    key = args['operation_id']
    if not isinstance(key, str) or not key.strip():
        raise ValueError('operation_id 必须为非空字符串。')
    doc, rev = _resolve_active_cad_document(root, args.get('document_id'), None)
    if args.get('expected_revision', rev) != rev:
        raise ValueError('CAD 修订已变化，请重新组装。')
    request = dict(args, document_id=doc, expected_revision=rev)
    digest = _compose_request_digest(request)
    receipt = _record(root).parent / 'compose' / (_compose_digest(key) + '.json')
    with _preview_lock(receipt):
        if receipt.exists():
            record = read_json_resilient(receipt, strict=True)
            if record['digest'] != digest and record['digest'] != _compose_digest(request):
                raise ValueError('operation_conflict：同一操作的文档、修订或参数已变化。')
            if (record['directory'] != str(root.resolve())
                    or record.get('workspace_id') != _load(root).get('workspace_id')
                    or record.get('session') != os.environ.get('PARTICRAFT_STUDIO_SESSION_ID')):
                raise ValueError('operation_unknown：工作区不匹配。')
            if 'result' in record:
                if _compose_digest(record['result']) != record.get('result_digest'):
                    raise ValueError('operation_unknown：组装回执不匹配。')
                state = _load(root)
                _verify_composition(root, record['result'], state)
                return _composition_replay(record['result'], state)
            if str(record.get('pending')).startswith('register:'):
                role = record['pending'].split(':', 1)[1]
                state = _load(root)
                matches = [dict(role=role, artifact_id=aid, sha256=src['sha256'])
                           for aid, src in state.get('asset_sources', {}).items()
                           if src.get('compose_registration') == [record['parent'], role] and src.get('role') == role]
                if len(matches) == 1:
                    _verified_registration(root, state, matches[0])
                    record['registrations'][role] = matches[0]
                    record['pending'] = None
                    atomic_json(receipt, record)
            if record.get('pending'):
                raise ValueError('operation_unknown：上次登记或发布结果未知，请核对后再操作。')
        else:
            record = dict(digest=digest, parent=str(uuid4()), directory=str(root.resolve()),
                          workspace_id=_load(root).get('workspace_id'), registrations={},
                          session=os.environ.get('PARTICRAFT_STUDIO_SESSION_ID'))
            atomic_json(receipt, record)
        result = _compose_once(root, request, adapter, model=model, journal=(receipt, record))
        result['operation_id'] = key
        record.update(result=result, result_digest=_compose_digest(result), pending=None)
        atomic_json(receipt, record)
        return result


def _compose_once(root, args, adapter, *, model, journal=None):
    from . import precision_cad

    parent = journal[1]['parent'] if journal else None
    raw_parts = args.get('parts')
    if not isinstance(raw_parts, list) or not raw_parts:
        raise ValueError('compose_solver_case 需要非空的 parts 部件列表。')

    output = _compose_output(args)
    global_spacing = args.get('spacing_mm')
    global_ppc_vec = _normalize_particles_per_axis(
        args.get('particles_per_axis'),
        'particles_per_axis',
    )

    fluid_material = None
    fluid_index = None
    indexed_parts: list[tuple[int, str, str, dict]] = []
    for idx, item in enumerate(raw_parts):
        if not isinstance(item, dict):
            raise ValueError(f'parts[{idx}] 必须是对象。')
        raw_part_name = item.get('name')
        if not isinstance(raw_part_name, str) or not raw_part_name.strip():
            raw_part_name = item.get('id')
        if not isinstance(raw_part_name, str) or not raw_part_name.strip():
            raise ValueError(f'parts[{idx}] 缺少必填部件名称字段 `name`（或兼容别名 `id`）。')
        part_name = raw_part_name.strip()
        raw_role = str(item.get('role') or '').strip().lower()
        role_map = {'rigid': 'rigid', 'deformable': 'deformable', 'solid': 'deformable', 'fluid': 'fluid', 'water': 'fluid'}
        if raw_role not in role_map:
            raise ValueError(f'parts[{idx}].role 无效（支持 rigid / deformable / fluid）：{raw_role}')
        if role_map[raw_role] == 'fluid':
            material = _normalize_fluid_material(item.get('material'))
            if fluid_material is None:
                fluid_material, fluid_index = material, idx
            elif material != fluid_material:
                differing = sorted(k for k in material.keys() | fluid_material.keys()
                                   if k not in material or k not in fluid_material or material[k] != fluid_material[k])
                raise ValueError(
                    f'parts[{idx}].material 与 parts[{fluid_index}].material 不一致（{", ".join(differing)}）。'
                    '当前求解器的所有液相区域共用一个 fluid.material，请统一材料或拆分算例。'
                )
        indexed_parts.append((idx, role_map[raw_role], part_name, item))

    doc_id, expected_rev = _resolve_active_cad_document(
        root,
        args.get('document_id'),
        args.get('expected_revision'),
    )
    # Rigid-first ordering guarantees subsequent deformable/fluid particle exports purge rigid interior overlap.
    role_priority = {'rigid': 0, 'deformable': 1, 'fluid': 2}
    ordered_parts = sorted(indexed_parts, key=lambda entry: (role_priority[entry[1]], entry[0]))

    used_role_tags: set[str] = set()
    document_assets: list[dict] = []
    prepared_records: dict[int, dict] = {}
    guides: list[dict] = []
    raw_overrides = args.get('overrides') if isinstance(args.get('overrides'), dict) else {}
    grid_inputs = (args.get('grid'), args.get('grid_override'), raw_overrides.get('grid'))
    # overrides.grid is the final layer. Mode aliases override the two earlier kind hints.
    merged_grid_override = {}
    for layer in grid_inputs:
        if isinstance(layer, dict):
            merged_grid_override = _deep_merge_dict(merged_grid_override, layer)
    final_grid = raw_overrides.get('grid')
    mode = args.get('grid_mode') or args.get('grid_kind') or merged_grid_override.get('kind', 'octree')
    if isinstance(final_grid, dict):
        mode = final_grid.get('kind', mode)
        raw_overrides = {k: v for k, v in raw_overrides.items() if k != 'grid'}
    elif 'grid' in raw_overrides:
        raise ValueError('overrides.grid 必须为对象。')
    grid_mode = str(mode).strip().lower()
    if grid_mode not in ('octree', 'uniform', 'orthogonal'):
        raise ValueError(f'grid_mode 无效（支持 octree / uniform / orthogonal）：{grid_mode}')
    explicit_grid = any(isinstance(g, dict) and not {'origin_m', 'cells', 'lengths_m', 'axes_m'}.isdisjoint(g)
                        for g in grid_inputs)
    refinement = args.get('octree_refinement', {})
    if isinstance(refinement, bool):
        refinement = {'enable': refinement}
    if not isinstance(refinement, dict):
        raise ValueError('octree_refinement 必须为布尔值或配置对象。')
    geometry_refinement = refinement.get('enable', bool(refinement))
    static_only = refinement.get('static_only', False)
    if (geometry_refinement or static_only) and grid_mode != 'octree':
        raise ValueError('局部加密需要 grid_mode=octree。')
    graded = grid_mode == 'octree' and bool(geometry_refinement or static_only or merged_grid_override.get('refinement')
                                           or merged_grid_override.get('particle_refinement'))
    explicit_grid |= graded

    plan = None
    if 'contact_grading' in args:
        from .contact_grid import contact_grid
        if (any(g is not None for g in grid_inputs) or 'rigids' in raw_overrides
                or any(args.get(k, 'orthogonal') != 'orthogonal' for k in ('grid_mode', 'grid_kind'))):
            raise ValueError('contact_grading 与显式 grid、非 orthogonal 模式或覆盖刚体列表冲突。')
        parts = []
        for idx, role, _, item in ordered_parts:
            counts = item.get('particles_per_axis')
            counts = global_ppc_vec if counts is None else _normalize_particles_per_axis(
                counts, f'parts[{idx}].particles_per_axis')
            pose = _normalize_rigid_pose(item.get('initial_pose')) if role == 'rigid' else None
            parts.append((role, item, counts, pose))
        plan = contact_grid(root, doc_id, expected_rev, parts, global_spacing, args['contact_grading'])
        if args['contact_grading'].get('estimate_only') or not plan['within_budget']:
            return dict(ok=plan['within_budget'], status='estimated' if plan['within_budget'] else 'over_budget',
                        composed=False, document_id=doc_id, revision=expected_rev, grid_plan=plan,
                        solver_validation='not_run', submittable=False,
                        summary='仅估算，未导出。' if plan['within_budget'] else
                        '候选数超过预算，未导出。请显式增大远场尺寸、近场尺寸或减少每轴粒子数。')
        grid_mode, merged_grid_override = 'orthogonal', plan['grid']
        explicit_grid = True

    elif (not explicit_grid and grid_mode == 'uniform'
          and any(role == 'rigid' for _, role, _, _ in ordered_parts)):
        # Probe only distributions. Analytic boxes can be legal far beyond the NPZ limit.
        from particraft_preprocessing.axes import build_axis
        for idx, role, part_id, item in ordered_parts:
            spacing = item.get('spacing_mm', global_spacing)
            if role == 'rigid' or spacing is None:
                continue
            counts = _normalize_particles_per_axis(item.get('particles_per_axis') or global_ppc_vec,
                                                   'particles_per_axis')
            probe = dict(document_id=doc_id, expected_revision=expected_rev, role=role,
                         spacing_mm=spacing, particles_per_axis=counts)
            if item.get('feature_ids'):
                ids = item['feature_ids']
                probe['feature_ids'] = [ids.strip()] if isinstance(ids, str) else ids
            if 'allow_analytic' in item:
                probe['allow_analytic'] = bool(item['allow_analytic'])
            probe.update(_compose_child(parent, 'probe', idx))
            info = precision_cad.invoke(root, 'prepare_precision_cad_solver_assets', probe,
                                        assembly=[], defer_particles=True)
            _check_part_preparation(root, idx, part_id, info)
            if info.get('representation') == 'pending_distribution':
                box = info['world_bounds_m']
                cells = [build_axis(box[i], box[i+3], spacing=float(spacing) * 1e-3, count_only=True) for i in range(3)]
                candidates = math.prod(cells) * math.prod(counts)
                if candidates > 5_000_000:
                    raise ValueError(f'Candidate subgrid ({candidates}) exceeds 5,000,000 points. '
                                     '请增大 spacing_mm，或使用 grid_mode=orthogonal、contact_grading.estimate_only=true 先估算。')

    for orig_idx, norm_role, part_id, item in ordered_parts:
        fids = item.get('feature_ids')
        if isinstance(fids, str) and fids.strip():
            fids = [fids.strip()]

        if norm_role == 'deformable':
            norm_mat = _normalize_solid_material(item.get('material'))
        elif norm_role == 'fluid':
            norm_mat = fluid_material
        else:
            norm_mat = {}

        if 'particles_per_axis' in item and item.get('particles_per_axis') is not None:
            part_ppc_vec = _normalize_particles_per_axis(
                item['particles_per_axis'],
                f'parts[{orig_idx}].particles_per_axis',
            )
        else:
            part_ppc_vec = list(global_ppc_vec)

        req_role_tag = item.get('role_tag')
        if not req_role_tag:
            slug = ''.join(ch if (ch.isalnum() or ch in '._-') else '_' for ch in part_id).strip('._-') or f'part_{orig_idx + 1}'
            base_tag = f'rigid_{slug}_surface' if norm_role == 'rigid' else f'{norm_role}_{slug}_particles'
            cand = base_tag if len(base_tag) <= 60 else base_tag[:31] + '_' + hashlib.sha256(base_tag.encode()).hexdigest()[:8]
            suffix_i = 2
            while cand in used_role_tags:
                cand = f'{base_tag[:56]}_{suffix_i}'
                suffix_i += 1
            req_role_tag = cand
        else:
            req_role_tag = str(req_role_tag).strip()
            if req_role_tag in used_role_tags:
                raise ValueError(f'parts 中存在重复的 role_tag：{req_role_tag}')

        prep_call: dict = {
            'document_id': doc_id,
            'expected_revision': expected_rev,
            'role': norm_role,
            'role_tag': req_role_tag,
        }
        if isinstance(fids, list) and fids:
            prep_call['feature_ids'] = fids
        part_init_vel = item.get('initial_velocity_m_s')
        if part_init_vel is None:
            part_init_vel = item.get('velocity_m_s')
        init_vel_list = list(part_init_vel) if part_init_vel is not None else None

        poses = [None]
        rigid_motion: dict | None = None
        rigid_pivot_world_m: list[float] | None = None
        rigid_recenter_to_centroid = False
        if norm_role == 'rigid':
            if isinstance(raw_overrides.get('rigids'), list):
                # Overrides replace the entire list. Resolve by asset role, not by body name.
                matches = [r for r in raw_overrides['rigids'] if isinstance(r, dict)
                           and r.get('mesh') == f'asset:{req_role_tag}']
                if not matches:
                    continue
                poses = [_normalize_rigid_pose(r.get('initial_pose')) for r in matches]
            else:
                poses = [_normalize_rigid_pose(item.get('initial_pose'))]
                rigid_motion, rigid_pivot_world_m, rigid_recenter_to_centroid = _normalize_rigid_motion_and_pivot(
                    item.get('motion'),
                    item,
                    init_vel_list,
                    poses[0],
                )
            if item.get('deflection_mm') is not None:
                prep_call['deflection_mm'] = item['deflection_mm']
        else:
            sp_val = item.get('spacing_mm', global_spacing)
            if sp_val is not None:
                prep_call['spacing_mm'] = sp_val
            prep_call['particles_per_axis'] = part_ppc_vec
            prep_call['density_kg_m3'] = float(norm_mat['density_kg_m3'])
            if 'allow_analytic' in item or graded:
                prep_call['allow_analytic'] = bool(item.get('allow_analytic', False))

        if norm_role == 'deformable' and item.get('fixed'):
            prep_call['fixed'] = True
        if norm_role == 'deformable' and (boundary := raw_overrides.get('boundary', args.get('boundary'))):
            prep_call['boundary'] = _normalize_compose_boundary(boundary)
        prep_call.update(_compose_child(parent, 'prepare', orig_idx))
        prep_res = precision_cad.invoke(
            root,
            'prepare_precision_cad_solver_assets',
            prep_call,
            assembly=_assembly_entries(prepared_records),
            initial_pose=poses[0],
            defer_particles=explicit_grid and norm_role != 'rigid',
            recenter_to_centroid=rigid_recenter_to_centroid,
            pivot_world_m=rigid_pivot_world_m,
        )
        if (norm_role == 'deformable' and prep_res.get('code') == 'empty_discretization'
                and prep_res.get('per_part_particle_counts') and len(indexed_parts) > 1):
            prep_res = dict(prep_res, ok=True, representation='unsampled', particle_count=0)
        _check_part_preparation(root, orig_idx, part_id, prep_res)

        if norm_role == 'rigid' and not isinstance(raw_overrides.get('rigids'), list):
            if isinstance(prep_res.get('initial_pose'), dict) and prep_res['initial_pose']:
                poses = [dict(prep_res['initial_pose'])]

        actual_tag = str(prep_res.get('role_tag') or req_role_tag)
        if actual_tag in used_role_tags:
            s_idx = 2
            while f'{actual_tag[:58]}_{s_idx}' in used_role_tags:
                s_idx += 1
            actual_tag = f'{actual_tag[:58]}_{s_idx}'
        used_role_tags.add(actual_tag)

        if isinstance(prep_res.get('discretization_guide'), dict):
            guides.append(prep_res['discretization_guide'])

        prepared_records[orig_idx] = {
            'part_id': part_id,
            'role': norm_role,
            'role_tag': actual_tag,
            'material': norm_mat,
            'ppc_vec': part_ppc_vec,
            'init_vel': init_vel_list,
            'spec': item,
            'poses': poses,
            'rigid_motion': rigid_motion,
            'prepared': prep_res,
            'prep_call': prep_call,
        }

    if not guides:
        raise ValueError('未能从 CAD 资产导出回执生成 discretization_guide。')

    grid_guide = _union_grid_guides(guides)
    base_grid = _compose_grid_from_guide(grid_mode, grid_guide, merged_grid_override)
    if graded and 'max_level' not in merged_grid_override:
        levels = [r.get('level', 1) for k in ('refinement', 'particle_refinement')
                  for r in merged_grid_override.get(k, []) if isinstance(r, dict)]
        base_grid['max_level'] = max([base_grid.get('max_level', 2), *levels])
    if static_only:
        base_grid.pop('adapt', None)
    if geometry_refinement or static_only:
        from particraft_cad.preprocess import cad_refinement
        base_grid['refinement'] = list(merged_grid_override.get('refinement', []))
        base_grid['refinement'] = cad_refinement(root, doc_id, expected_rev, base_grid, refinement)
    if graded and not any(base_grid.get(k) for k in ('adapt', 'refinement', 'particle_refinement')):
        base_grid['max_level'] = 0

    rigid_entries: list[dict] = []
    deformable_entries: list[dict] = []
    fluid_entries: list[dict] = []

    for idx in sorted(prepared_records):
        rec = prepared_records[idx]
        p_role = rec['role']
        p_id = rec['part_id']
        p_tag = rec['role_tag']
        p_spec = rec['spec']
        p_vel = rec['init_vel']
        if p_role == 'rigid':
            if isinstance(rec.get('rigid_motion'), dict):
                motion = dict(rec['rigid_motion'])
            else:
                motion, _, _ = _normalize_rigid_motion_and_pivot(
                    p_spec.get('motion'),
                    p_spec,
                    p_vel,
                    rec['poses'][0] if rec['poses'] else None,
                )
            if motion.get('kind') == 'dynamic':
                mp_unit = rec['prepared'].get('mass_properties_unit')
                if isinstance(mp_unit, dict):
                    vol_m3 = mp_unit.get('volume_m3')
                    unit_inertia = mp_unit.get('unit_inertia_m5')
                    if isinstance(vol_m3, (int, float)) and math.isfinite(vol_m3) and float(vol_m3) > 0.0:
                        if 'mass_kg' not in motion and isinstance(motion.get('density_kg_m3'), (int, float)):
                            rho_val = float(motion['density_kg_m3'])
                            if math.isfinite(rho_val) and rho_val > 0.0:
                                motion['mass_kg'] = rho_val * float(vol_m3)
                        if 'inertia_kg_m2' not in motion and unit_inertia is not None:
                            density_eff = None
                            if isinstance(motion.get('mass_kg'), (int, float)) and float(motion['mass_kg']) > 0.0:
                                density_eff = float(motion['mass_kg']) / float(vol_m3)
                            elif isinstance(motion.get('density_kg_m3'), (int, float)) and float(motion['density_kg_m3']) > 0.0:
                                density_eff = float(motion['density_kg_m3'])
                            if density_eff is not None:
                                auto_inertia = _format_inertia_kg_m2(unit_inertia, density_eff)
                                if auto_inertia is not None:
                                    motion['inertia_kg_m2'] = auto_inertia
            r_item: dict = {
                'id': p_id,
                'mesh': f'asset:{p_tag}',
                'motion': motion,
            }
            norm_pose = rec['poses'][0]
            if norm_pose:
                r_item['initial_pose'] = norm_pose
            if p_spec.get('friction_coefficient') is not None:
                r_item['friction_coefficient'] = float(p_spec['friction_coefficient'])
            rigid_entries.append(r_item)
        elif p_role == 'deformable' and rec['prepared'].get('representation') != 'unsampled':
            deformable_entries.append(rec)
        elif p_role == 'fluid':
            fluid_entries.append(rec)

    if not deformable_entries and not fluid_entries and any(
            rec['prepared'].get('representation') == 'unsampled' for rec in prepared_records.values()):
        raise ValueError('empty_discretization：全部介质均无有效粒子。')

    case_name = str(args.get('title') or args.get('name') or 'particraft_unified_case').strip() or 'particraft_unified_case'
    parameters: dict = {
        'schema_version': '1.1',
        'name': case_name,
        'grid': base_grid,
    }

    if len(deformable_entries) == 1 and not deformable_entries[0]['spec'].get('fixed'):
        d_rec = deformable_entries[0]
        d_prep = d_rec['prepared']
        if d_prep.get('representation') == 'analytic':
            d_init: dict = {
                'kind': 'box',
                'bounds_m': list(d_prep['analytic']['bounds_m']),
                'npp_cell': list(d_rec['ppc_vec']),
            }
        else:
            d_init = {
                'kind': 'distribution',
                'file': f"asset:{d_rec['role_tag']}",
                'reference_bounds_m': list(d_prep['world_bounds_m']),
            }
        if d_rec['init_vel'] is not None:
            d_init['velocity_m_s'] = list(d_rec['init_vel'])
        parameters['mpm'] = {'material': d_rec['material'], 'initial': d_init}
    elif deformable_entries:
        regions_list: list[dict] = []
        for d_rec in deformable_entries:
            d_prep = d_rec['prepared']
            if d_prep.get('representation') == 'analytic':
                reg_entry: dict = {
                    'name': d_rec['part_id'],
                    'kind': 'box',
                    'bounds_m': list(d_prep['analytic']['bounds_m']),
                    'npp_cell': list(d_rec['ppc_vec']),
                    'material': d_rec['material'],
                }
            else:
                reg_entry = {
                    'name': d_rec['part_id'],
                    'kind': 'distribution',
                    'file': f"asset:{d_rec['role_tag']}",
                    'reference_bounds_m': list(d_prep['world_bounds_m']),
                    'material': d_rec['material'],
                }
            if d_rec['init_vel'] is not None:
                reg_entry['velocity_m_s'] = list(d_rec['init_vel'])
            if d_rec['spec'].get('fixed'):
                reg_entry['fixed'] = True
            regions_list.append(reg_entry)
        parameters['mpm'] = {'regions': regions_list}

    if len(fluid_entries) == 1:
        f_rec = fluid_entries[0]
        f_prep = f_rec['prepared']
        if f_prep.get('representation') == 'analytic':
            f_init: dict = {
                'kind': 'box',
                'bounds_m': list(f_prep['analytic']['bounds_m']),
            }
        else:
            f_init = {
                'kind': 'distribution',
                'file': f"asset:{f_rec['role_tag']}",
            }
        # A distribution stores positions but does not set the inlet lattice.
        # Both representations need the reference pitch in the frozen input.
        f_init['npp_cell'] = list(f_rec['ppc_vec'])
        if f_rec['init_vel'] is not None:
            f_init['velocity_m_s'] = list(f_rec['init_vel'])
        parameters['fluid'] = {'material': f_rec['material'], 'initial': f_init}
    elif len(fluid_entries) > 1:
        f_regions: list[dict] = []
        for f_rec in fluid_entries:
            f_prep = f_rec['prepared']
            if f_prep.get('representation') == 'analytic':
                f_reg: dict = {
                    'name': f_rec['part_id'],
                    'kind': 'box',
                    'bounds_m': list(f_prep['analytic']['bounds_m']),
                }
            else:
                f_reg = {
                    'name': f_rec['part_id'],
                    'kind': 'distribution',
                    'file': f"asset:{f_rec['role_tag']}",
                }
            f_reg['npp_cell'] = list(f_rec['ppc_vec'])
            if f_rec['init_vel'] is not None:
                f_reg['velocity_m_s'] = list(f_rec['init_vel'])
            f_regions.append(f_reg)
        # Native region synthesis seeds from regions only. The single inlet
        # pitch comes from initial, with explicit overrides merged below.
        pitches = {tuple(region['npp_cell']) for region in f_regions}
        reference = list(next(iter(pitches))) if len(pitches) == 1 else list(global_ppc_vec)
        parameters['fluid'] = {
            'material': fluid_material, 'regions': f_regions,
            'initial': {'kind': 'empty', 'npp_cell': reference},
        }
    else:
        has_inlet_boundary = (
            _boundary_has_fluid_inlets(args.get('boundary'))
            or _boundary_has_fluid_inlets(raw_overrides.get('boundary'))
        )
        raw_override_fluid = raw_overrides.get('fluid') if isinstance(raw_overrides.get('fluid'), dict) else None
        raw_top_fluid_mat = args.get('fluid_material')
        if has_inlet_boundary or raw_top_fluid_mat is not None or raw_override_fluid is not None:
            raw_fmat = raw_top_fluid_mat
            if raw_fmat is None and raw_override_fluid is not None:
                raw_fmat = raw_override_fluid.get('material')
            norm_fmat = _normalize_fluid_material(raw_fmat)
            parameters['fluid'] = {
                'material': norm_fmat,
                'initial': {'kind': 'empty', 'npp_cell': list(global_ppc_vec)},
            }
            if raw_override_fluid is not None and isinstance(raw_override_fluid.get('material'), dict):
                cleaned_fluid_override = dict(raw_override_fluid)
                cleaned_fluid_override['material'] = _normalize_fluid_material(raw_override_fluid['material'])
                raw_overrides = {**raw_overrides, 'fluid': cleaned_fluid_override}

    user_coupling = args.get('coupling') if isinstance(args.get('coupling'), dict) else None
    if ('mpm' in parameters and 'fluid' in parameters) or user_coupling is not None:
        # Native defaults and grain-based closure depend on which keys survive the override merge.
        parameters['coupling'] = dict(user_coupling or {})

    if rigid_entries:
        parameters['rigids'] = rigid_entries

    if isinstance(args.get('boundary'), dict) and args['boundary']:
        parameters['boundary'] = _normalize_compose_boundary(args['boundary'])

    raw_loads = dict(args['loads']) if isinstance(args.get('loads'), dict) else {}
    for g_alias in ('gravity', 'body_acceleration', 'g'):
        if g_alias in raw_loads and 'gravity_m_s2' not in raw_loads:
            raw_loads['gravity_m_s2'] = raw_loads.pop(g_alias)
    raw_loads.setdefault('gravity_m_s2', [0.0, 0.0, -9.81])
    parameters['loads'] = raw_loads

    raw_time = dict(args['time']) if isinstance(args.get('time'), dict) else {}
    for end_alias in ('total_time', 'duration_s', 't_end', 'end_time_s'):
        if end_alias in raw_time and 'end_s' not in raw_time:
            raw_time['end_s'] = raw_time.pop(end_alias)
    for dt_alias in ('dt', 'dt_s', 'time_step_s'):
        if dt_alias in raw_time and 'initial_dt_s' not in raw_time:
            raw_time['initial_dt_s'] = raw_time.pop(dt_alias)
    raw_time.setdefault('end_s', 1.0)
    parameters['time'] = raw_time

    if isinstance(args.get('stages'), list) and args['stages']:
        parameters['stages'] = list(args['stages'])

    if isinstance(args.get('advanced'), dict) and args['advanced']:
        parameters['advanced'] = dict(args['advanced'])

    if raw_overrides:
        parameters = _deep_merge_dict(parameters, raw_overrides)
    if isinstance(parameters.get('boundary'), dict) and parameters['boundary']:
        parameters['boundary'] = _normalize_compose_boundary(parameters['boundary'])
    parameters['output'] = output

    # Synchronize guide-synthesized explicit octree criteria with actual rigid IDs and validate explicit rules.
    final_grid_cfg = parameters.get('grid')
    if isinstance(final_grid_cfg, dict) and final_grid_cfg.get('kind') == 'octree':
        from particraft_preprocessing.octree_preview import effective_octree_adapt

        _normalize_unambiguous_adapt_bands(final_grid_cfg)

        user_set_adapt_or_ref = 'adapt' in merged_grid_override or (graded and 'adapt' not in final_grid_cfg)
        raw_ml = final_grid_cfg.get('max_level', 1)
        eff_ml = int(raw_ml) if isinstance(raw_ml, int) and not isinstance(raw_ml, bool) else 1
        if eff_ml >= 1 and not user_set_adapt_or_ref:
            adapt_blk = final_grid_cfg.get('adapt')
            if isinstance(adapt_blk, dict) and isinstance(adapt_blk.get('contact_zones'), list) and rigid_entries:
                actual_rids = [str(r['id']) for r in rigid_entries if isinstance(r, dict) and r.get('id')]
                if actual_rids and isinstance(adapt_blk['contact_zones'][0], dict):
                    adapt_blk['contact_zones'][0]['rigids'] = actual_rids
            elif 'adapt' not in final_grid_cfg and not final_grid_cfg.get('refinement'):
                # Synthesize fallback explicit criteria when guide did not provide recommended_octree_grid.
                grid_box = _cad_grid_bounds(final_grid_cfg) or [0.0, 0.0, 0.0, 1.0, 1.0, 1.0]
                span_ref = max(max(grid_box[3 + i] - grid_box[i] for i in range(3)), 0.1)
                band_dist = round(max(0.05 * span_ref, 1.0e-3), 6)
                if rigid_entries or fluid_entries:
                    syn_adapt: dict = {'mode': 'explicit', 'every_steps': 5}
                    if rigid_entries:
                        rids = [str(r['id']) for r in rigid_entries if isinstance(r, dict) and r.get('id')] or ['*']
                        syn_adapt['contact_zones'] = [
                            {
                                'rigids': rids,
                                'near_media_only': True,
                                'bands': [{'level': eff_ml, 'distance_m': band_dist}],
                            }
                        ]
                    if fluid_entries:
                        syn_adapt['liquid_surface'] = {
                            'level': min(2, eff_ml),
                            'min_speed_m_s': 0.15,
                            'bounds_m': list(grid_box),
                        }
                    final_grid_cfg['adapt'] = syn_adapt
                else:
                    final_grid_cfg['refinement'] = [{'level': eff_ml, 'bounds_m': list(grid_box)}]
        effective_octree_adapt(final_grid_cfg)

    issues = _cad_seed_issues(parameters, prepared_records)
    if issues:
        first = issues[0]
        rejected = dict(ok=False, composed=False, status='invalid', code=first['code'], error_code=first['code'],
                        issues=issues, summary=first['message'] + first['hint'])
        state = _load(root)
        if state.get('validation_id'):
            state.pop('validation_id')
            state.pop('idempotency_key', None)
            state['last_validation'] = rejected
            _save(root, state)
            _authority(root, validation_id=None)
        return rejected

    # Only now are the inherited origin, explicit axes and final overrides known.
    for idx, rec in prepared_records.items():
        if rec['prepared'].get('representation') != 'pending_distribution':
            continue
        phase = parameters.get('fluid' if rec['role'] == 'fluid' else 'mpm')
        seeds = phase.get('regions', [phase.get('initial')]) if isinstance(phase, dict) else []
        active = [s for s in (seeds if isinstance(seeds, list) else []) if isinstance(s, dict) and s.get('kind') == 'distribution'
                  and s.get('file') == f"asset:{rec['role_tag']}"]
        grid = _cad_particle_grid(parameters['grid']) if active else None
        if any(s.get('fixed') for s in active):
            rec['prep_call']['fixed'] = True
        result = precision_cad.invoke(root, 'prepare_precision_cad_solver_assets', dict(rec['prep_call'], **_compose_child(parent, 'grid', idx)),
                                      particle_grid=grid,
                                      assembly=_assembly_entries(prepared_records, omit=rec))
        if (rec['role'] == 'deformable' and result.get('code') == 'empty_discretization'
                and result.get('per_part_particle_counts') and active and len(indexed_parts) > 1):
            if 'regions' in phase:
                phase['regions'] = [seed for seed in seeds if seed not in active]
            if 'regions' not in phase or not phase['regions']:
                parameters.pop('mpm', None)
                if not parameters.get('coupling'):
                    parameters.pop('coupling', None)
            if 'fluid' in parameters or 'mpm' in parameters:
                rec['prepared'] = dict(result, representation='unsampled', particle_count=0)
                continue
        _check_part_preparation(root, idx, rec['part_id'], result)
        if rec['role'] == 'deformable' and active:
            # Keep explicit overrides. Replace only a generated provisional reference box.
            mpm_override = raw_overrides.get('mpm') or {}
            if isinstance(mpm_override, dict) and 'regions' not in mpm_override:
                initial_override = mpm_override.get('initial') or {}
                if 'reference_bounds_m' not in initial_override:
                    for seed in active:
                        seed['reference_bounds_m'] = result['world_bounds_m']
        rec['prepared'] = result
        guides.append(result['discretization_guide'])
    grid_guide = _union_grid_guides(guides)

    client, _ = _client(root)
    if isinstance(args.get('assets'), list):
        for extra_asset in args['assets']:
            if isinstance(extra_asset, dict):
                document_assets.append(dict(extra_asset))
    generated_assets = []
    for rec in prepared_records.values():
        path = rec['prepared'].get('asset_path')
        if path:
            role = rec['role_tag']
            if journal:
                receipt, record = journal
                record.update(workspace_id=_load(root).get('workspace_id'), pending='register:' + role)
                atomic_json(receipt, record)
            if journal and role in record['registrations']:
                ref = record['registrations'][role]
                _verified_registration(root, _load(root), ref)
                registered = dict(document_asset=ref)
            elif journal:
                registered = _register_solver_asset(root, client, _load(root), dict(path=path, role=role),
                                                    compose_registration=[parent, role])
            else:
                registered = invoke(root, 'register_solver_asset', {'path': path, 'role': role}, adapter)
            if journal:
                ref = registered['document_asset']
                if ref['sha256'] != rec['prepared']['sha256'] or ref['role'] != role:
                    raise ValueError('operation_unknown：登记与导出不匹配。')
                record['registrations'][role] = ref
                record['pending'] = None
                atomic_json(receipt, record)
            generated_assets.append(registered['document_asset'])
            document_assets.append(registered['document_asset'])

    if journal:
        receipt, record = journal
        record.update(workspace_id=_load(root).get('workspace_id'), pending='publish')
        atomic_json(receipt, record)
    if not preprocessing_only():
        parameters, document_assets, _ = _resolve_and_bind_udf_assets(
            root, client, _load(root), parameters, document_assets
        )

    if isinstance(parameters.get('loads'), dict) and isinstance(parameters['loads'].get('geostatic'), dict):
        parameters['loads'] = dict(parameters['loads'])
        parameters['loads']['geostatic'] = _normalize_geostatic_controls(
            parameters['loads']['geostatic'],
            has_solid='mpm' in parameters,
            has_fluid='fluid' in parameters,
            time_cfg=parameters.get('time') if isinstance(parameters.get('time'), dict) else None,
        )

    composed_dir = contained(root, 'inputs')
    composed_dir.mkdir(parents=True, exist_ok=True)
    composed_path = composed_dir / f'composed-case-{uuid4().hex[:12]}.json'
    diagnostics = summarize_cad(prepared_records[k] for k in sorted(prepared_records))
    diagnostic_fields = {'cad_diagnostics': diagnostics} if diagnostics else {}
    draft_info = dict(**diagnostic_fields, preview_request=dict(input_path=str(composed_path), document_id=doc_id,
                                                               expected_revision=expected_rev))
    generated_roles = {a['role'] for a in generated_assets}

    def write_draft(state):
        atomic_json(composed_path, {'parameters': parameters, 'assets': document_assets})
        digest = hashlib.sha256(composed_path.read_bytes()).hexdigest()
        draft_info['composed_input_sha256'] = draft_info['preview_request']['input_sha256'] = digest
        # Equal input bytes can belong to distinct CAD revisions. Bind each generated file separately.
        state.setdefault('cad_drafts', {})[str(composed_path.resolve())] = dict(
            **diagnostic_fields, **_draft_workspace(root, state), document_id=doc_id, revision=expected_rev,
            input_sha256=digest, assets=document_assets, parameters_sha256=_compose_digest(parameters),
            generated_ids=[a['artifact_id'] for a in document_assets if a['role'] in generated_roles])

    state = _load(root)
    write_draft(state)
    _clear_current_validation(root, state)
    if plan:
        draft_info['grid_plan'] = plan

    prepared_summary = [
        {
            'part_id': prepared_records[i]['part_id'],
            'role': prepared_records[i]['role'],
            'role_tag': prepared_records[i]['role_tag'],
            'representation': prepared_records[i]['prepared'].get('representation'),
            'asset_path': prepared_records[i]['prepared'].get('asset_path'),
            **{k: prepared_records[i]['prepared'][k] for k in ('particle_grid_source', 'particle_spacing_xyz_m', 'octree_graded', 'octree_leaf_levels', 'pruned_floating_islands')
               if k in prepared_records[i]['prepared']},
            **({'particles_per_axis': prepared_records[i]['ppc_vec']} if prepared_records[i]['role'] != 'rigid' else {}),
            'particle_count': prepared_records[i]['prepared'].get('particle_count', 0),
            'excluded_rigid_particles': prepared_records[i]['prepared'].get('excluded_rigid_particles', 0),
        }
        for i in sorted(prepared_records)
    ]

    default_cadence = all({'frame_count', 'time_interval'}.isdisjoint(layer.get('output', {}))
                          for layer in (args, raw_overrides))
    host_guardrail_advisories = evaluate_modeling_guardrails(parameters)
    per_part_counts = {part['part_id']: part['particle_count'] for part in prepared_summary}
    compose_extra_warnings = [
        dict(warning, part_id=rec['part_id']) for rec in prepared_records.values()
        for warning in rec['prepared'].get('warnings', [])
        if warning.get('code') == 'THIN_PART_UNDER_RESOLVED'
    ]
    seen_compose_codes: set[str] = set()
    for adv in host_guardrail_advisories:
        if (
            isinstance(adv, dict)
            and adv.get('severity') == 'warning'
            and adv.get('code') in ('OCTREE_UNBOUNDED_SURFACE_RISK', 'COUPLED_DRY_DENSITY_SANITY')
            and adv.get('code') not in seen_compose_codes
        ):
            compose_extra_warnings.append(dict(adv))
            seen_compose_codes.add(adv['code'])

    if args.get('validate', True) is False:
        warning = None if default_cadence else _snapshot_override_warning(parameters)
        all_compose_warnings = ([warning] if warning else []) + compose_extra_warnings
        return {
            'ok': True,
            'composed': True,
            'status': 'composed',
            **draft_info, 'input_sha256': draft_info['composed_input_sha256'], 'solver_validation': 'not_run', 'submittable': False,
            'summary': '已按先刚体后粒子顺序导出 CAD 资产、登记唯一 role 资产并生成完整 SI UnifiedCase 参数（未执行求解器校验）。'
                       + (warning['message'] if warning else ''),
            **({'warnings': all_compose_warnings} if all_compose_warnings else {}),
            **({'modeling_advisories': host_guardrail_advisories} if host_guardrail_advisories else {}),
            'document_id': doc_id,
            'revision': expected_rev,
            'parameters': parameters,
            'assets': document_assets,
            'prepared_parts': prepared_summary,
            'per_part_particle_counts': per_part_counts,
            'discretization_guide': grid_guide,
            'composed_case_path': str(composed_path),
        }

    effective_model = model
    if effective_model is None:
        doc_state = engineering._document(root)
        sim_geom = engineering.simulation_geometry(root, doc_state)
        if sim_geom:
            effective_model = {'document': doc_state, 'sources': sim_geom}

    refreshed_state = _load(root)
    val_args = {
        'parameters': parameters,
        'assets': document_assets,
        'title': case_name,
    }
    if isinstance(args.get('assumptions'), list):
        val_args['assumptions'] = args['assumptions']
    val_result = _validate(root, client, refreshed_state, val_args, model=effective_model,
                           default_cadence=default_cadence,
                           **diagnostic_fields, cad_source={'document_id': doc_id, 'revision': expected_rev})
    if pruned := val_result.get('pruned_floating_islands'):
        document = json.loads(Path(val_result['input_path']).read_bytes())['document']
        parameters, document_assets = document['parameters'], document['assets']
        state = _load(root)
        for item in pruned:
            ref = item['asset']
            generated_roles.add(ref['role'])
            for part in prepared_summary:
                if part['role_tag'] == ref['role']:
                    path = Path(state['asset_sources'][ref['artifact_id']]['path'])
                    part['asset_path'] = path.relative_to(root.resolve()).as_posix()
                    part['particle_count'] -= item['pruned_particle_count']
                    per_part_counts[part['part_id']] = part['particle_count']
        write_draft(state)
        _save(root, state)
    # Analytic boxes have no particle file. Use the actual preview after exclusions.
    seed_counts = (val_result.get('input_preview') or {}).get('seed_counts') or {}
    for phase_key, counts in seed_counts.items():
        phase = parameters.get(phase_key) or {}
        seeds = phase.get('regions') or [phase.get('initial')]
        if len(seeds) != len(counts):
            continue
        for seed, count in zip(seeds, counts):
            if not isinstance(seed, dict) or seed.get('kind') != 'box':
                continue
            for part in prepared_summary:
                if part['representation'] != 'analytic' or part['role'] != ('fluid' if phase_key == 'fluid' else 'deformable'):
                    continue
                if len(seeds) == 1 or seed.get('name') == part['part_id']:
                    part['particle_count'] = per_part_counts[part['part_id']] = count
    analytic_ids = {p['part_id'] for p in prepared_summary if p['representation'] == 'analytic'}
    for warning in compose_extra_warnings:
        if warning.get('code') == 'THIN_PART_UNDER_RESOLVED' and warning.get('part_id') in analytic_ids:
            warning['particle_count'] = per_part_counts[warning['part_id']]
    merged_val_warnings = list(val_result.get('warnings') or [])
    existing_val_codes = {w.get('code') for w in merged_val_warnings if isinstance(w, dict) and w.get('code')}
    for cw in compose_extra_warnings:
        if cw.get('code') == 'THIN_PART_UNDER_RESOLVED' or cw.get('code') not in existing_val_codes:
            merged_val_warnings.append(cw)
            existing_val_codes.add(cw.get('code'))
    return {
        **draft_info,
        **val_result,
        **({'warnings': merged_val_warnings} if merged_val_warnings else {}),
        'composed': True,
        'document_id': doc_id,
        'revision': expected_rev,
        'parameters': parameters,
        'assets': document_assets,
        'prepared_parts': prepared_summary,
        'per_part_particle_counts': per_part_counts,
        'discretization_guide': grid_guide,
        'composed_case_path': str(composed_path),
    }


_IMPORT_ASSET_KEYS = frozenset({
    'mesh',
    'file',
    'motion_file',
    'pose_file',
    'pose_table',
    'pose_table_file',
    'csv',
    'csv_file',
    'script',
    'source_path',
    'module_path',
})
_IMPORT_ASSET_EXTS = ('.npz', '.stl', '.obj', '.ply', '.csv', '.py')
_CASE_SUFFIXES = ('.json', '.yaml', '.yml')
_CANDIDATE_CASE_FILENAMES = (
    'case.yaml',
    'case.yml',
    'case.json',
    'input.yaml',
    'input.yml',
    'input.json',
    'solver_input.json',
    'unified_case.yaml',
    'unified_case.yml',
    'unified_case.json',
)
_EXCLUDED_DIR_CASE_NAMES = frozenset({
    'assets.json',
    'receipt.json',
    'manifest.json',
    'result.json',
    'result-manifest.json',
    'summary.json',
    'conversation.json',
    'workflow.json',
    'state.json',
})


def _discover_case_file_in_dir(folder: Path, allowed) -> Path:
    from .input_preview import load_case_parameters_from_path

    candidates = [
        path for path in sorted(folder.iterdir())
        if path.suffix.lower() in _CASE_SUFFIXES
        and path.name.lower() not in _EXCLUDED_DIR_CASE_NAMES
        and not path.name.lower().endswith('.meta.json')
        and allowed(path.resolve()) and path.is_file()
    ]
    for name in _CANDIDATE_CASE_FILENAMES:
        for path in candidates:
            if path.name.lower() == name:
                return path.resolve()
    for path in candidates:
        try:
            parameters, _, _ = load_case_parameters_from_path(path)
        except (OSError, ValueError):
            continue
        if ('grid' in parameters and any(phase in parameters for phase in ('mpm', 'fluid', 'rigids'))) or is_legacy_pre_v1_case(parameters):
            return path.resolve()
    raise ValueError(f'在目录 {folder} 中未找到 UnifiedCase 求解输入文件（.json / .yaml / .yml）。')


def _extract_rms_max(raw_rms: object) -> float | None:
    vals: list[float] = []
    if isinstance(raw_rms, (list, tuple)):
        for item in raw_rms:
            if not isinstance(item, bool) and isinstance(item, (int, float)) and math.isfinite(float(item)):
                vals.append(abs(float(item)))
    elif isinstance(raw_rms, dict):
        for item in raw_rms.values():
            if not isinstance(item, bool) and isinstance(item, (int, float)) and math.isfinite(float(item)):
                vals.append(abs(float(item)))
    if vals:
        return max(vals)
    return None


def _format_equilibrium_job_summary(job_doc: dict) -> str | None:
    if not isinstance(job_doc, dict) or job_doc.get('status') != 'running':
        return None
    prog = job_doc.get('progress') if isinstance(job_doc.get('progress'), dict) else {}
    diag = prog.get('diagnostics') if isinstance(prog.get('diagnostics'), dict) else {}
    is_eq = False
    if prog.get('phase') == 'equilibrating':
        is_eq = True
    elif diag.get('native_stage') == 'equilibrating':
        is_eq = True
    if not is_eq:
        return None
    parts: list[str] = ['已读取真实计算状态：初始地应力平衡中']
    eq_step = diag.get('equilibrium_step')
    if not isinstance(eq_step, bool) and isinstance(eq_step, (int, float)):
        parts.append(f'平衡步数 {int(eq_step)}')
    eq_t = diag.get('equilibrium_time_s')
    eq_end = diag.get('equilibrium_end_s')
    if not isinstance(eq_t, bool) and isinstance(eq_t, (int, float)) and math.isfinite(float(eq_t)):
        if not isinstance(eq_end, bool) and isinstance(eq_end, (int, float)) and float(eq_end) > 0.0:
            parts.append(f'平衡时间 {float(eq_t):.4g} / {float(eq_end):.4g} s')
        else:
            parts.append(f'平衡时间 {float(eq_t):.4g} s')
    max_rms = diag.get('equilibrium_max_rms_speed_m_s')
    if isinstance(max_rms, bool) or not isinstance(max_rms, (int, float)) or not math.isfinite(float(max_rms)):
        max_rms = _extract_rms_max(diag.get('equilibrium_rms_speeds_m_s'))
    else:
        max_rms = float(max_rms)
    if max_rms is not None:
        parts.append(f'最大 RMS 速度 {max_rms:.3e} m/s')
    return '（'.join([parts[0], '，'.join(parts[1:]) + '）。']) if len(parts) > 1 else parts[0] + '。'


def _register_solver_asset(root, client, state, args, *, compose_registration=None):
    path = _input_file(root, args['path'])
    role = args['role']
    with path.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    value = next((item for item in state.get('assets', {}).values()
                  if item.get('role') == role and item.get('sha256') == digest), None)
    if value is None:
        value = client.upload_artifact(
            path, name=path.name, role=role, media_type=args.get('media_type', 'application/octet-stream'),
        )
    state.setdefault('assets', {})[value['artifact_id']] = value
    state.setdefault('asset_sources', {})[value['artifact_id']] = dict(path=str(path), sha256=value['sha256'], role=role)
    if compose_registration:
        state['asset_sources'][value['artifact_id']]['compose_registration'] = compose_registration
    _save(root, state)
    engineering.reconcile(root)
    return dict(ok=True, summary='已登记真实求解资产，完整字节保持。', asset=value,
                document_asset=dict(role=role, artifact_id=value['artifact_id'], sha256=value['sha256']))


def _authorized_import(root, path, adapter):
    if path.is_relative_to(root):
        return True
    grants = adapter.workflow().get('allowedImports', []) if adapter is not None else []
    return any(path == grant or (grant.is_dir() and path.is_relative_to(grant))
               for grant in (Path(item).resolve() for item in grants))


def _case_asset_files(case_dir, allowed):
    manifest = case_dir / 'assets.json'
    if not allowed(manifest.resolve()) or not manifest.is_file():
        return {}
    value = read_json_resilient(manifest, strict=True)
    entries = value.items() if isinstance(value, dict) else ()
    if isinstance(value, list):
        entries = ((None, entry) for entry in value)
    files = {}
    for key, entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get('role'), str):
            continue
        filename = entry.get('staged_file') or entry.get('filename') or entry.get('name') or key
        if isinstance(filename, str):
            files.setdefault(entry['role'], []).append((case_dir / filename, entry.get('sha256')))
    return files


def _extract_cross_platform_basename(raw_value: str) -> str:
    cleaned = raw_value.strip().replace('\\', '/')
    return cleaned.rsplit('/', 1)[-1].strip()


def _infer_expected_asset_kind(field: str | None, path_tokens: tuple[str, ...]) -> str | None:
    if field == 'mesh':
        return 'rigid_mesh'
    if 'rigids' in path_tokens and field == 'file' and 'motion' not in path_tokens:
        return 'rigid_mesh'
    if field == 'file' and any(token in path_tokens for token in ('mpm', 'fluid')):
        return 'distribution'
    return None


def _inspect_npz_asset(path: Path) -> dict[str, object]:
    import numpy as np

    try:
        with np.load(path, allow_pickle=False) as archive:
            keys = set(archive.files)
            if {'vertices', 'triangles'}.issubset(keys):
                return {
                    'kind': 'rigid_mesh',
                    'v1_compatible': True,
                    'count': int(archive['vertices'].shape[0]) if archive['vertices'].ndim >= 1 else None,
                    'face_count': int(archive['triangles'].shape[0]) if archive['triangles'].ndim >= 1 else None,
                }
            if {'vertices', 'faces'}.issubset(keys):
                return {
                    'kind': 'rigid_mesh',
                    'v1_compatible': False,
                    'count': int(archive['vertices'].shape[0]) if archive['vertices'].ndim >= 1 else None,
                    'face_count': int(archive['faces'].shape[0]) if archive['faces'].ndim >= 1 else None,
                }
            if {'positions', 'domain_sizes', 'mass', 'volume', 'particle_id'}.issubset(keys):
                return {
                    'kind': 'distribution',
                    'v1_compatible': True,
                    'count': int(archive['positions'].shape[0]) if archive['positions'].ndim >= 1 else None,
                    'face_count': None,
                }
            pos_keys = ('positions', 'position', 'coordinates', 'coords', 'positions_m', 'points', 'x', 'pos', 'px0')
            measure_keys = ('volume', 'mass', 'domain_sizes', 'domain_size', 'width')
            pos_hit = next((k for k in pos_keys if k in keys), None)
            if pos_hit is not None and any(mk in keys for mk in measure_keys):
                arr = archive[pos_hit]
                return {
                    'kind': 'distribution',
                    'v1_compatible': False,
                    'count': int(arr.shape[0]) if arr.ndim >= 1 else None,
                    'face_count': None,
                }
    except (OSError, ValueError, KeyError):
        pass
    return {'kind': 'unknown', 'v1_compatible': False, 'count': None, 'face_count': None}


def _load_manifest_asset_entries(case_dir: Path, allowed) -> list[dict[str, object]]:
    manifest = case_dir / 'assets.json'
    if not allowed(manifest.resolve()) or not manifest.is_file():
        return []
    value = read_json_resilient(manifest, strict=True)
    raw_entries = value.items() if isinstance(value, dict) else ()
    if isinstance(value, list):
        raw_entries = ((None, item) for item in value)
    entries: list[dict[str, object]] = []
    for key, entry in raw_entries:
        if not isinstance(entry, dict):
            continue
        filename = entry.get('staged_file') or entry.get('filename') or entry.get('name') or key
        if not isinstance(filename, str) or not filename.strip():
            continue
        file_path = (case_dir / filename).resolve()
        if not allowed(file_path) or not file_path.is_file():
            continue
        original = entry.get('original')
        declared_sha = entry.get('sha256')
        entries.append({
            'filename': Path(filename).name,
            'path': file_path,
            'original_basename': _extract_cross_platform_basename(original) if isinstance(original, str) and original.strip() else '',
            'declared_sha256': str(declared_sha).strip().lower() if isinstance(declared_sha, str) and declared_sha.strip() else None,
            'role': entry.get('role') if isinstance(entry.get('role'), str) else None,
        })
    entries.sort(key=lambda item: str(item['path']))
    return entries


def _import_solver_case(root: Path, client, state: dict, args: dict, adapter=None) -> dict:
    from urllib.parse import unquote
    from .input_preview import load_case_parameters_from_path
    from .full_results import UNIFIED_SOLVER

    root = root.resolve()
    raw_path = args.get('case_path')
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError('import_solver_case 需要非空的 case_path 参数。')
    raw_path = raw_path.strip().strip('"\'')
    if raw_path.lower().startswith('file://'):
        raw_path = unquote(raw_path[7:])
        if os.name == 'nt' and re.match(r'^/[A-Za-z]:', raw_path):
            raw_path = raw_path[1:]
    target = (root / raw_path).resolve()

    granted = None

    def allowed(path):
        nonlocal granted
        if path.is_relative_to(root):
            return True
        if granted is None:
            imports = adapter.workflow().get('allowedImports', []) if adapter is not None else []
            granted = [Path(item).resolve() for item in imports]
        return any(path == grant or (grant.is_dir() and path.is_relative_to(grant)) for grant in granted)

    if not allowed(target):
        raise ValueError('case_path 不在当前对话工作区内，也不是用户已授权导入的文件或目录。')
    case_file = _discover_case_file_in_dir(target, allowed) if target.is_dir() else target
    parameters, envelope_assets, _ = load_case_parameters_from_path(case_file)
    case_dir = case_file.parent

    legacy_migration: dict | None = None
    if is_legacy_pre_v1_case(parameters):
        parameters, legacy_migration = migrate_legacy_case(parameters, fallback_name=case_file.stem)

    parameters = _deep_merge_dict(parameters, args.get('overrides') or {})
    if issue := _axes_error(parameters.get('grid')):
        return issue

    # CLI output directories belong to the source environment. Public jobs own their output location.
    if isinstance(parameters.get('output'), dict):
        parameters['output'].pop('dir', None)
    rigids = parameters.get('rigids')
    for rigid in rigids if isinstance(rigids, list) else []:
        motion = rigid.get('motion') if isinstance(rigid, dict) else None
        if isinstance(motion, dict) and 'pose_table' in motion:
            alias = motion['pose_table']
            if isinstance(alias, dict):
                alias = alias.get('file') or alias.get('path') or alias.get('csv')
            if isinstance(alias, str):
                motion.pop('pose_table')
                motion.setdefault('file', alias)
                motion.setdefault('kind', 'pose_table')

    title = str(args.get('title') or parameters.get('name') or case_file.stem)
    sources = state.get('asset_sources', {})
    local_refs: dict[str, dict[str, dict]] = {}
    for aid, info in sources.items():
        role, digest = info['role'], info['sha256']
        local_refs.setdefault(role, {}).setdefault(digest, dict(role=role, artifact_id=aid, sha256=digest))

    paths: dict[Path, tuple[str, bytes, str]] = {}
    assets: dict[str, dict | None] = {}
    role_files = None
    manifest_entries_cache: list[dict[str, object]] | None = None
    npz_info_cache: dict[Path, dict[str, object]] = {}
    consumed_paths: set[Path] = set()

    def get_manifest_entries() -> list[dict[str, object]]:
        nonlocal manifest_entries_cache
        if manifest_entries_cache is None:
            manifest_entries_cache = _load_manifest_asset_entries(case_dir, allowed)
        return manifest_entries_cache

    def get_npz_info(path: Path) -> dict[str, object]:
        resolved = path.resolve()
        if resolved not in npz_info_cache:
            npz_info_cache[resolved] = _inspect_npz_asset(resolved)
        return npz_info_cache[resolved]

    def read_asset(path, role):
        path = path.resolve()
        if not allowed(path):
            raise ValueError(f'算例引用的资产超出已授权范围：{path.name}。请授权包含算例和资产的目录。')
        if not path.is_file():
            raise ValueError(f'资产角色 {role} 的文件不存在：{path}。')
        if path in paths:
            _, raw, digest = paths[path]
        else:
            raw = path.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
        return path, raw, digest

    def read_verified_manifest_entry(entry: dict[str, object], role_label: str):
        path = entry['path']
        source = read_asset(path, role_label)
        declared = entry.get('declared_sha256')
        if declared is not None and str(declared).lower() != source[2]:
            raise ValueError(f'资产 {entry["filename"]} 的 assets.json 声明与实际 SHA-256 冲突。')
        return source

    def dedup_manifest_sources(entries: list[dict[str, object]], role_label: str) -> dict[str, tuple[Path, bytes, str]]:
        by_digest: dict[str, tuple[Path, bytes, str]] = {}
        for entry in entries:
            src = read_verified_manifest_entry(entry, role_label)
            by_digest.setdefault(src[2], src)
        return by_digest

    def filter_entries_by_kind(entries: list[dict[str, object]], expected_kind: str | None) -> list[dict[str, object]]:
        if expected_kind not in ('distribution', 'rigid_mesh'):
            return list(entries)
        matched = [
            entry for entry in entries
            if entry['path'].suffix.lower() == '.npz' and get_npz_info(entry['path']).get('kind') == expected_kind
        ]
        v1_matched = [entry for entry in matched if get_npz_info(entry['path']).get('v1_compatible')]
        return v1_matched if v1_matched else matched

    def resolve_stale_path(raw_value: str, *, expected_kind: str | None, field: str | None):
        normalized_parts = [part for part in raw_value.strip().replace('\\', '/').split('/') if part]
        if '..' in normalized_parts:
            return None
        basename = _extract_cross_platform_basename(raw_value)
        if not basename or basename in ('.', '..'):
            return None
        entries = get_manifest_entries()
        # 1. Check same directory / assets subdirectory for same-basename file
        local_match = None
        for cand in (case_dir / basename, case_dir / 'assets' / basename):
            resolved_cand = cand.resolve()
            if allowed(resolved_cand) and resolved_cand.is_file():
                local_match = resolved_cand
                break
        if local_match is not None:
            local_source = read_asset(local_match, local_match.stem)
            for entry in entries:
                if entry['path'] == local_match and entry.get('declared_sha256') is not None:
                    if str(entry['declared_sha256']).lower() != local_source[2]:
                        raise ValueError(f'资产 {local_match.name} 的 assets.json 声明与实际 SHA-256 冲突。')
            # If the same-basename NPZ is pre-v1 legacy format and assets.json ships a uniquely
            # matching v1-compatible NPZ of the same semantic kind & element count, prefer the v1 asset.
            if local_match.suffix.lower() == '.npz' and expected_kind in ('distribution', 'rigid_mesh'):
                local_info = get_npz_info(local_match)
                if not local_info.get('v1_compatible'):
                    v1_entries = [
                        entry for entry in entries
                        if entry['path'] != local_match
                        and entry['path'].suffix.lower() == '.npz'
                        and get_npz_info(entry['path']).get('kind') == expected_kind
                        and get_npz_info(entry['path']).get('v1_compatible')
                    ]
                    if local_info.get('count') is not None:
                        count_matched = [
                            entry for entry in v1_entries
                            if get_npz_info(entry['path']).get('count') == local_info.get('count')
                            and (expected_kind != 'rigid_mesh' or get_npz_info(entry['path']).get('face_count') == local_info.get('face_count'))
                        ]
                        if count_matched:
                            v1_entries = count_matched
                    if v1_entries:
                        unique_v1 = dedup_manifest_sources(v1_entries, local_match.stem)
                        if len(unique_v1) == 1:
                            return next(iter(unique_v1.values()))
                        if len(unique_v1) > 1:
                            raise ValueError(f'资产 {basename} 在 assets.json 中存在多个不同内容的 v1 候选文件，无法唯一消歧。')
            return local_source

        # 2. Match assets.json entry by original basename or staged filename
        base_lower = basename.lower()
        name_matches = [
            entry for entry in entries
            if entry['original_basename'].lower() == base_lower or entry['filename'].lower() == base_lower
        ]
        if name_matches:
            unique = dedup_manifest_sources(name_matches, Path(basename).stem)
            if len(unique) > 1:
                raise ValueError(f'assets.json 中存在多个匹配 {basename} 的不同内容资产，无法唯一消歧，请显式指定路径或 SHA-256。')
            chosen = next(iter(unique.values()))
            if expected_kind in ('distribution', 'rigid_mesh') and chosen[0].suffix.lower() == '.npz':
                cand_kind = get_npz_info(chosen[0]).get('kind')
                if cand_kind in ('distribution', 'rigid_mesh') and cand_kind != expected_kind:
                    return None
            return chosen

        # 3. Deterministic semantic NPZ disambiguation via assets.json (unconsumed entries)
        if expected_kind in ('distribution', 'rigid_mesh') and Path(basename).suffix.lower() == '.npz':
            unconsumed = [entry for entry in entries if entry['path'] not in consumed_paths]
            kind_matches = filter_entries_by_kind(unconsumed, expected_kind)
            if kind_matches:
                unique = dedup_manifest_sources(kind_matches, Path(basename).stem)
                if len(unique) == 1:
                    return next(iter(unique.values()))
                if len(unique) > 1:
                    raise ValueError(f'资产 {basename}（字段 {field}）在 assets.json 中存在多个候选资产且无法唯一消歧，请显式指定路径或 SHA-256。')
        return None

    def resolve_placeholder(*, expected_kind: str | None, field: str | None):
        entries = [entry for entry in get_manifest_entries() if entry['path'] not in consumed_paths]
        candidates = filter_entries_by_kind(entries, expected_kind)
        if not candidates:
            raise ValueError(f'资产占位符 <asset>（字段 {field}）在 assets.json 中找不到唯一匹配的可用资产。')
        unique = dedup_manifest_sources(candidates, field or 'asset')
        if len(unique) > 1:
            raise ValueError(f'资产占位符 <asset>（字段 {field}）在 assets.json 中存在多个候选资产且无法唯一消歧，请显式指定路径、role 或 SHA-256。')
        return next(iter(unique.values()))

    def bind(source, desired_role=None, receipt=None):
        path, raw, digest = source
        consumed_paths.add(path)
        if path in paths:
            return paths[path][0]
        slug = desired_role or re.sub(r'[^A-Za-z0-9_.-]', '_', path.stem).strip('._-') or 'imported_asset'
        role = desired_role if receipt else slug[:60]
        index = 2
        while (role in assets or (role != desired_role and role in requested_roles)
               or (not receipt and role in local_refs and digest not in local_refs[role])):
            role = f'{slug[:56]}_{index}'
            index += 1
        paths[path] = (role, raw, digest)
        assets[role] = receipt or local_refs.get(role, {}).get(digest)
        return role

    def resolve_role(role):
        nonlocal role_files
        candidates = local_refs.get(role, {})
        digests = set()
        receipt = source = None
        foreign_id = None
        for ref in envelope_assets:
            if ref.get('role') != role:
                continue
            aid = ref.get('artifact_id')
            if aid:
                info = sources.get(aid) if isinstance(aid, str) else None
                if info:
                    digests.add(info['sha256'])
                    receipt = dict(role=role, artifact_id=aid, sha256=info['sha256'])
                else:
                    foreign_id = aid
            if ref.get('sha256'):
                digests.add(str(ref['sha256']).lower())
            if 'path' in ref:
                filename = ref['path']
                if not isinstance(filename, str) or not filename.strip():
                    raise ValueError(f'资产角色 {role} 的 path 需要非空文件路径。')
                source = read_asset(case_dir / filename, role)
                digests.add(source[2])
        if len(digests) > 1:
            raise ValueError(f'资产角色 {role} 的文件、artifact_id 或 SHA-256 内容冲突，请核对来源。')
        expected = next(iter(digests), None)
        receipt = receipt or candidates.get(expected)
        if source:
            if role_files is None:
                role_files = _case_asset_files(case_dir, allowed)
            for path, declared in role_files.get(role, ()):
                if path.resolve() == source[0] and declared is not None and str(declared).lower() != source[2]:
                    raise ValueError(f'资产角色 {role} 的 assets.json 声明与 {path.name} 实际 SHA-256 冲突。')
            return bind(source, role, receipt)
        if receipt:
            assets[role] = receipt
            return role

        # Portable receipts may refer to files shipped beside the case.
        if role_files is None:
            role_files = _case_asset_files(case_dir, allowed)
        if role in role_files:
            selected = None
            ambiguous = False
            for path, declared in sorted(role_files[role], key=lambda entry: entry[0]):
                candidate = read_asset(path, role)
                digest = candidate[2]
                if declared is not None and str(declared).lower() != digest:
                    raise ValueError(f'资产角色 {role} 的 assets.json 声明与 {path.name} 实际 SHA-256 冲突。')
                if expected and digest != expected:
                    continue
                if selected is None:
                    selected = candidate
                elif digest != selected[2]:
                    ambiguous = True
            if ambiguous:
                raise ValueError(f'资产角色 {role} 在 assets.json 有多个不同内容，请指定 path、artifact_id 或 SHA-256。')
            if selected is None:
                raise ValueError(f'资产角色 {role} 的 assets.json 文件与 SHA-256 冲突。')
            return bind(selected, role)
        if role and Path(role).name == role:
            for ext in ('', *_IMPORT_ASSET_EXTS):
                path = case_dir / (role + ext)
                if path.is_file():
                    source = read_asset(path, role)
                    if not expected or source[2] == expected:
                        return bind(source, role)
        if expected or foreign_id:
            raise ValueError(f'资产角色 {role} 找不到匹配的文件或登记资产：{expected or foreign_id}。')
        if len(candidates) > 1:
            raise ValueError(f'资产角色 {role} 有多个不同内容，请指定 path、artifact_id 或 SHA-256。')
        if candidates:
            assets[role] = next(iter(candidates.values()))
        return role

    # Reserve referenced roles before generating names for direct file paths.
    def referenced_roles(value):
        if isinstance(value, (dict, list)):
            for item in value.values() if isinstance(value, dict) else value:
                yield from referenced_roles(item)
        elif isinstance(value, str) and value.startswith('asset:'):
            yield value.removeprefix('asset:')

    requested_roles = dict.fromkeys(referenced_roles(parameters))
    resolved_roles = {role: resolve_role(role) for role in requested_roles}

    def rewrite_explicit(value, field=None, path_tokens=()):
        if isinstance(value, dict):
            return {key: rewrite_explicit(item, key, (*path_tokens, key)) for key, item in value.items()}
        if isinstance(value, list):
            return [rewrite_explicit(item, field, path_tokens) for item in value]
        if not isinstance(value, str):
            return value
        if value.startswith('asset:'):
            role = value.removeprefix('asset:')
            return 'asset:' + resolved_roles[role]
        if value.strip() == '<asset>':
            return value
        if '://' not in value and (Path(value).suffix.lower() in _IMPORT_ASSET_EXTS or field in _IMPORT_ASSET_KEYS):
            path = case_dir / value
            if path.is_file():
                return 'asset:' + bind(read_asset(path, path.stem))
            expected_kind = _infer_expected_asset_kind(field, path_tokens)
            recovered = resolve_stale_path(value, expected_kind=expected_kind, field=field)
            if recovered is not None:
                return 'asset:' + bind(recovered)
        return value

    def rewrite_placeholders(value, field=None, path_tokens=()):
        if isinstance(value, dict):
            return {key: rewrite_placeholders(item, key, (*path_tokens, key)) for key, item in value.items()}
        if isinstance(value, list):
            return [rewrite_placeholders(item, field, path_tokens) for item in value]
        if isinstance(value, str) and value.strip() == '<asset>':
            expected_kind = _infer_expected_asset_kind(field, path_tokens)
            resolved_src = resolve_placeholder(expected_kind=expected_kind, field=field)
            return 'asset:' + bind(resolved_src)
        return value

    parameters = rewrite_explicit(parameters)
    parameters = rewrite_placeholders(parameters)
    imported_assets = []
    for source, (role, raw, digest) in paths.items():
        staged = contained(root, f'inputs/imported-assets/{digest}/{source.name}')
        if not staged.is_file() or hashlib.sha256(staged.read_bytes()).hexdigest() != digest:
            atomic_bytes(staged, raw)
        if assets[role] is None:
            registered = _register_solver_asset(root, client, state, {'path': str(staged), 'role': role})
            assets[role] = registered['document_asset']
        imported_assets.append({**assets[role], 'source_path': str(source), 'staged_path': str(staged)})

    document_assets = list(assets.values())
    staged_case = contained(root, f'inputs/imported-case-{uuid4().hex}.json')
    atomic_json(staged_case, {'parameters': parameters, 'assets': document_assets})
    should_validate = args.get('validate', True)
    validation = {}
    if should_validate:
        validation = _validate(root, client, state, {
            'parameters': parameters, 'assets': document_assets, 'title': title,
        }, imported_case=True)
    else:
        _clear_current_validation(root, state)
    validation_id = validation.get('validation_id')
    valid = None
    if should_validate:
        valid = bool(validation_id and validation.get('ok'))
    if not valid:
        validation_id = None
    preview = validation.get('input_preview')
    extra_import_warnings = list(validation.get('warnings') or [])
    if not should_validate:
        diag_issues, _ = _diagnose_npz_double_origin_offset(
            root,
            parameters,
            asset_sources=state.get('asset_sources'),
            document_assets=document_assets,
            input_path=str(staged_case),
        )
        if diag_issues:
            extra_import_warnings.extend(diag_issues)
        if not preview or not preview.get('ok'):
            preview = _input_preview(root, parameters, validation_id or staged_case.stem, str(staged_case),
                                     solver_id=UNIFIED_SOLVER, show=False, document_assets=document_assets)
    elif (valid or validation.get('ok')) and (not preview or not preview.get('ok')):
        preview = _input_preview(
            root,
            parameters,
            validation_id or validation.get('preparation_id') or staged_case.stem,
            str(staged_case),
            solver_id=UNIFIED_SOLVER,
            show=False,
            document_assets=document_assets,
        )
    summary = f'已导入算例 {case_file.name}，登记 {len(imported_assets)} 个求解依赖资产。'
    if legacy_migration is not None:
        summary += '已自动将 pre-v1 旧版算例迁移为 UnifiedCase v1。'
        # Recompute after overrides so the summary describes the effective input.
        legacy_migration.pop('fluid_geometry_filter', None)
        if geometry := initial_geometry_filter(parameters):
            legacy_migration['fluid_geometry_filter'] = geometry
            summary += f"流体初始子区域过滤形状为 {geometry['shape']}"
            if 'radius_m' in geometry:
                summary += f"，半径 {geometry['radius_m']} m"
            if 'center_m' in geometry:
                summary += f"，中心 {geometry['center_m']} m"
            summary += '。'
    if valid:
        next_step = f'可使用 validation_id={validation_id} 提交计算。需要查看图层时调用 show_solver_input_preview。'
    elif not should_validate:
        next_step = '使用 validate=true 重新导入以获取可提交的 validation_id。'
    elif validation.get('ok'):
        next_step = '当前运行时只支持准备输入。请使用可用的求解器校验并获取 validation_id。'
    else:
        next_step = '请根据 issues 与 field_corrections，使用 overrides 局部修正后重新导入。'
    payload = {
        **validation, 'ok': bool(valid or not should_validate or validation.get('ok')), 'imported': True,
        'legacy_migrated': bool(legacy_migration is not None),
        'summary': summary + (validation.get('summary') or ''),
        'case_path': str(case_file), 'staged_case_path': str(staged_case),
        'validation_id': validation_id, 'valid': valid,
        'issues': validation.get('issues') or [], 'field_corrections': validation.get('field_corrections') or [],
        'warnings': extra_import_warnings, 'imported_assets': imported_assets, 'assets': document_assets,
        'parameters': parameters, 'input_preview': preview, 'next_step': next_step,
    }
    if legacy_migration is not None:
        payload['legacy_migration'] = legacy_migration
    return sanitize_public_error_payload(payload)


_BOUNDARY_FACE_PLANE_MAP: dict[str, tuple[tuple[str, ...], str]] = {
    'x_min': (('x_min',), 'x'),
    'x_max': (('x_max',), 'x'),
    'y_min': (('y_min',), 'y'),
    'y_max': (('y_max',), 'y'),
    'z_min': (('z_min',), 'z'),
    'z_max': (('z_max',), 'z'),
    'x_sides': (('x_min', 'x_max'), 'x'),
    'y_sides': (('y_min', 'y_max'), 'y'),
    'z_sides': (('z_min', 'z_max'), 'z'),
}
_BOUNDARY_FIXED_ALIASES = frozenset({'fixed', 'no_slip', 'noslip', 'clamped', 'wall'})
_BOUNDARY_SLIP_ALIASES = frozenset({'slip', 'roller', 'free_slip', 'freeslip', 'normal'})
_BOUNDARY_OPEN_ALIASES = frozenset({'open', 'free', 'none'})


def _normalize_compose_boundary(raw_boundary: dict) -> dict:
    """Pass standard boundary.walls/faces lists intact; safely normalize unambiguous dict boundary.faces -> walls."""
    out = dict(raw_boundary)
    faces = out.get('faces')
    if not isinstance(faces, dict) or not faces:
        return out
    converted_walls: list[dict] = []
    for raw_plane, raw_kind in faces.items():
        if not isinstance(raw_plane, str) or not isinstance(raw_kind, str):
            return out
        plane_key = raw_plane.strip().lower()
        kind_key = raw_kind.strip().lower()
        plane_spec = _BOUNDARY_FACE_PLANE_MAP.get(plane_key)
        if plane_spec is None:
            return out
        planes, normal_axis = plane_spec
        if kind_key in _BOUNDARY_FIXED_ALIASES:
            axes = ['x', 'y', 'z']
        elif kind_key in _BOUNDARY_SLIP_ALIASES:
            axes = [normal_axis]
        elif kind_key in _BOUNDARY_OPEN_ALIASES:
            continue
        else:
            return out
        for p_name in planes:
            converted_walls.append({'plane': p_name, 'axes': list(axes)})
    out.pop('faces', None)
    existing_walls = out.get('walls')
    if isinstance(existing_walls, list):
        out['walls'] = [*existing_walls, *converted_walls]
    elif existing_walls is None:
        out['walls'] = converted_walls
    return out


def _dedup_schema_slice(node: object, _seen: dict[str, str] | None = None) -> object:
    """Losslessly deduplicate repeated oneOf mirrors, empty boilerplate, and identical alias sub-schemas in section slices."""
    if _seen is None:
        _seen = {}
    if isinstance(node, list):
        return [_dedup_schema_slice(v, _seen) for v in node]
    if not isinstance(node, dict):
        return node
    out: dict = {}
    parent_props = node.get('properties')
    for k, v in node.items():
        if k == 'description' and v == '':
            continue
        if k == 'x-unit' and v == '1':
            continue
        if k == 'oneOf' and isinstance(v, list) and isinstance(parent_props, dict):
            compact_alts = []
            for alt in v:
                if isinstance(alt, dict) and alt.get('properties') == parent_props:
                    compact_alts.append({
                        **{ak: av for ak, av in alt.items() if ak != 'properties'},
                        'properties': '(same as parent properties)',
                    })
                else:
                    compact_alts.append(_dedup_schema_slice(alt, _seen))
            out[k] = compact_alts
            continue
        if k == 'properties' and isinstance(v, dict):
            new_props: dict = {}
            for pk, pv in v.items():
                if isinstance(pv, dict):
                    sig = json.dumps(pv, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
                    if len(sig) >= 300 and sig in _seen:
                        new_props[pk] = {'alias_of': _seen[sig], 'type': pv.get('type')}
                        continue
                    if len(sig) >= 300:
                        _seen[sig] = pk
                new_props[pk] = _dedup_schema_slice(pv, _seen)
            out[k] = new_props
            continue
        out[k] = _dedup_schema_slice(v, _seen)
    return out


def _select_section_quick_reference(prefix: str, qref: object) -> dict | None:
    """Extract only section-relevant quick_reference entries instead of dumping the full global block."""
    if not isinstance(qref, dict) or not qref:
        return None
    norm = prefix.strip().lower().split('.', 1)[0]
    key_map: dict[str, tuple[str, ...]] = {
        'grid': ('octree_refinement_guide', 'octree_amr'),
        'octree': ('octree_refinement_guide', 'octree_amr'),
        'udf': ('tier2_udf_sdk', 'tier1_expressions'),
        'udf_sdk': ('tier2_udf_sdk', 'tier1_expressions'),
        'solid': ('constitutive_models', 'prestretch', 'capability_boundaries'),
        'mpm': ('constitutive_models', 'prestretch', 'capability_boundaries'),
        'loads': ('geostatic',),
        'boundary': ('fluid_ports',),
    }
    wanted = key_map.get(norm)
    if not wanted:
        return None
    picked = {k: qref[k] for k in wanted if k in qref}
    return picked or None


def _compact_pointer_guardrails(raw_pointer: str, prefix: str | None = None) -> dict[str, str]:
    """Select only domain-relevant guardrails for a targeted JSON pointer query to keep payload < 3 KB."""
    haystack = f"{prefix or ''} {raw_pointer}".lower()
    selected: dict[str, str] = {}
    if any(tok in haystack for tok in ('geostatic', 'excavat', 'stages', 'loads')):
        selected['geotechnical_staged_excavation'] = ENGINEERING_GUARDRAILS['geotechnical_staged_excavation']
    if any(tok in haystack for tok in ('grid', 'octree', 'adapt', 'refinement')):
        selected['octree_explicit_refinement'] = ENGINEERING_GUARDRAILS['octree_explicit_refinement']
    if any(tok in haystack for tok in ('coupled', 'coupling', 'density', 'porosity', 'mpm', 'solid')):
        selected['coupled_dry_density'] = ENGINEERING_GUARDRAILS['coupled_dry_density']
    if any(tok in haystack for tok in ('split', 'fracture', 'brittle')):
        selected['brittle_fracture_boundary'] = ENGINEERING_GUARDRAILS['brittle_fracture_boundary']
    if any(tok in haystack for tok in ('boundary', 'inlet', 'outlet', 'seepage', 'flux')):
        selected['arbitrary_fluid_ports'] = ENGINEERING_GUARDRAILS['arbitrary_fluid_ports']
    return selected


def _resolve_pointer_with_section_fallback(slice_val: object, full_schema: object, raw_pointer: str) -> tuple[object, str]:
    """Resolve JSON pointer against section/parameter_path slice first, falling back to root/native schema."""
    candidates: list[tuple[object, str, str]] = []
    if slice_val is not None:
        candidates.append((slice_val, raw_pointer, raw_pointer))
        if isinstance(slice_val, dict):
            if isinstance(slice_val.get('schema'), dict):
                candidates.append((slice_val['schema'], raw_pointer, raw_pointer))
            if isinstance(slice_val.get('schemas'), dict) and raw_pointer.startswith('/properties/'):
                candidates.append(({'properties': slice_val['schemas']}, raw_pointer, raw_pointer))
    candidates.append((full_schema, raw_pointer, raw_pointer))
    if isinstance(full_schema, dict):
        props = full_schema.get('properties')
        if isinstance(props, dict) and isinstance(props.get('parameters'), dict):
            if not raw_pointer.startswith('/properties/parameters'):
                candidates.append((props['parameters'], raw_pointer, '/properties/parameters' + raw_pointer))
        elif raw_pointer.startswith('/properties/parameters/'):
            stripped = raw_pointer[len('/properties/parameters'):]
            candidates.append((full_schema, stripped, stripped))

    first_err: ValueError | None = None
    for target, ptr_query, canonical_ptr in candidates:
        try:
            return _pointer(target, ptr_query), canonical_ptr
        except ValueError as exc:
            if first_err is None:
                first_err = exc
    if first_err is not None:
        raise first_err
    return _pointer(full_schema, raw_pointer), raw_pointer


def _section_pointer(section):
    return '/sections/' + section.replace('~', '~0').replace('/', '~1')


def invoke(root: Path, name: str, args: dict, adapter=None, *, model=None, view_guard=None):
    editing = name in ('validate_solver_input', 'compose_solver_case', 'create_model')
    try:
        result = _invoke(root, name, args, adapter, model=model, view_guard=view_guard)
    except Exception as error:
        if editing:
            mark_validation_stale(root, name, failure=error)
        raise
    if editing and result.get('ok') is False:
        mark_validation_stale(root, name, failure=result)
    return result


def _invoke(root: Path, name: str, args: dict, adapter=None, *, model=None, view_guard=None):
    if preprocessing_only() and name in ('submit_solver_job', 'submit_job', 'run_simulation'):
        return unavailable()
    if name == 'compose_solver_case':
        return _compose_solver_case(root, args, adapter, model=model)
    if name == 'inspect_project_image':
        from . import image_delivery
        allowed = adapter.workflow().get('allowedImports', []) if adapter is not None else []
        return image_delivery.inspect_image(root, args, allowed_paths=allowed)
    if name == 'read_project_python_log':
        from . import project_python
        session_id = project_python.studio_session(root, getattr(adapter, 'metadata', {}))
        return project_python.read_log(root, args, session_id=session_id)
    if name == 'show_solver_input_preview':
        if args.get('input_path'):
            from . import input_preview
            from .full_results import UNIFIED_SOLVER
            path = (root / args['input_path']).resolve(strict=True)
            if not _authorized_import(root.resolve(), path, adapter):
                raise ValueError('请选择当前对话中的求解器输入文件或已授权附件。')
            if path.suffix.lower() not in ('.json', '.yaml', '.yml'):
                raise ValueError('请选择统一 MPM 的 JSON 或 YAML 输入文件（.json / .yaml / .yml）。')
            parameters, _env_assets, raw = input_preview.load_case_parameters_from_path(path)
            if (not isinstance(parameters, dict) or parameters.get('schema_version') not in (1, '1', '1.0', '1.1', 1.1)
                    or parameters.get('solver', 'coupled') != 'coupled'
                    or not any(phase in parameters for phase in ('mpm', 'fluid', 'rigids'))):
                raise ValueError('统一 MPM 输入需要 schema_version: 1（或 1.1）及 mpm、fluid 或 rigids 定义。')
            identity = 'unified-input-' + hashlib.sha256(raw).hexdigest()
            if 'input_sha256' in args and args['input_sha256'] != identity.removeprefix('unified-input-'):
                raise ValueError('输入文件已改变，请重新组装后预览。')
            source = {}
            state = _load(root)
            draft = state.get('cad_drafts', {}).get(str(path))
            if draft is not None or 'document_id' in args or 'expected_revision' in args:
                if (not draft or any(draft.get(k) != v for k, v in _draft_workspace(root, state).items())
                        or args.get('document_id') != draft['document_id']
                        or type(args.get('expected_revision')) is not int
                        or args['expected_revision'] != draft['revision']):
                    raise ValueError('草案工作区、文档或修订不匹配，请重新组装后预览。')
                if (args.get('input_sha256') != draft['input_sha256']
                        or _env_assets != draft['assets']):
                    raise ValueError('草案输入文件或资产不匹配，请重新组装后预览。')
                doc, rev = _resolve_active_cad_document(root, draft['document_id'], None)
                if doc != draft['document_id'] or rev != draft['revision']:
                    raise ValueError('CAD 修订已变化，请重新组装后预览。')
                source = dict(document_id=doc, revision=rev)
                if draft.get('cad_diagnostics'):
                    source['cad_diagnostics'] = draft['cad_diagnostics']
                sources = state.get('asset_sources')
                for asset in _env_assets:
                    if not input_preview._resolve_distribution_file(
                            root, 'asset:' + asset['role'], asset_sources=sources, document_assets=_env_assets):
                        raise ValueError('草案资产缺失或内容已改变，请重新组装。')
            result = _input_preview(
                root,
                parameters,
                identity,
                str(path),
                solver_id=UNIFIED_SOLVER,
                layers=args.get('layers'),
                document_assets=_env_assets or None, draft_source=source,
            )
            if source and not result.get('displayed'):
                result['ok'] = False
            return dict(result, **source, solver_validation='not_run', submittable=False,
                        status='preview_requested' if result.get('displayed') else 'preview_unavailable',
                        input_sha256=identity.removeprefix('unified-input-'))
        if preprocessing_only():
            state = _load(root)
            if not state.get('prepared_input') or not state.get('input_path'):
                raise ValueError('请先准备当前模型输入文件。')
            envelope = read_json_resilient(Path(state['input_path']), strict=True)
            solver_id = (envelope.get('solver') or {}).get('id')
            result = _input_preview(
                root, envelope['document']['parameters'], state['preparation_id'], state['input_path'],
                solver_id=solver_id, layers=args.get('layers'),
            )
            return dict(result, preparation_id=state['preparation_id'], solver_validation='not_run')
        return _show_input_preview(root, args)
    if name in {'show_solver_result', 'open_solver_result'} and args.get('run_result_path'):
        from . import unified_results
        if args.get('manifest_path') or args.get('job_id', 'current') != 'current':
            raise ValueError('离线运行文件、公共结果清单和作业 ID 请单独选择。')
        client = unified_results.open_run(root, args['run_result_path'], revision=args.get('manifest_revision'))
        return _show_result(root, args, client, client.source['job_id'], client.source, adapter)
    source = None
    if name in {'get_solver_results', 'get_results'} and args.get('run_result_path'):
        from . import result_analytics
        if args.get('manifest_path') or args.get('job_id', 'current') != 'current':
            raise ValueError('离线运行文件、公共结果清单和作业 ID 请单独选择。')
        client = result_analytics.open_isolated_run(root, args['run_result_path'], revision=args.get('manifest_revision'))
        state = _load(root)
        job_id = client.source['job_id']
        source = client.source
    elif name in RESULT_READ_NAMES:
        reference = _result_reference_args(root, args, adapter)
        client, state, job_id, source = _checked_result_context(root, reference, view_guard)
    else:
        client, state = _client(root)
    if name == 'get_solver_capabilities':
        descriptor, protocol = _descriptor(client)
        payload = dict(ok=True, summary=('已读取随包输入格式资料；本版未安装求解器，无法提交运行。' if preprocessing_only()
                                    else '已读取新默认求解器的实际版本、完整能力与限制。'), capabilities=descriptor,
                    protocol=protocol,
                    engineering_guardrails=ENGINEERING_GUARDRAILS,
                    discovery_documents={kind: descriptor.get('discovery', {}).get(key)
                                         for kind, key in DISCOVERY_RULES.items() if key in descriptor.get('discovery', {})})
        if not preprocessing_only() and _is_local_managed_solver_target(client):
            from . import cuda_setup

            cuda_diag = cuda_setup.quick_diagnosis(env=os.environ)
            if cuda_diag.get('error_code') == 'cuda_runtime_missing':
                payload['local_cuda_runtime'] = cuda_diag
        return payload
    if name in {'get_solver_profile', 'get_material_schema'}:
        descriptor, _ = _descriptor(client)
        kind = args.get('kind', 'catalog' if name == 'get_material_schema' else 'schema')
        value, path, ref = _rule(root, client, descriptor, kind)
        raw_pointer = args.get('pointer')
        has_explicit_pointer = 'pointer' in args and isinstance(raw_pointer, str) and raw_pointer != ''
        prefix = args.get('parameter_path') or args.get('section')
        # A compact profile directory appends escaped field names to the section root.
        # Resolve this namespace separately from native and wrapper JSON Schema pointers.
        section_pointer = (name == 'get_solver_profile' and kind in ('schema', 'native_schema')
                           and has_explicit_pointer and raw_pointer.startswith('/sections/'))
        if section_pointer:
            section = raw_pointer.split('/', 3)[2].replace('~1', '/').replace('~0', '~')
            if not section or (prefix and prefix != section):
                raise ValueError('参数分片与 JSON pointer 指定的 section 不一致。')
            prefix = section
        targeted_slice = bool(prefix) and not args.get('full') and not has_explicit_pointer
        response = dict(ok=True, summary='已读取并保存求解器发布的完整参数规则。', path=str(path), sha256=ref['sha256'],
                        top_level=list(value) if isinstance(value, dict) else None,
                        source=dict(solver=descriptor['solver'], descriptor_revision=descriptor.get('revision'),
                                    profile=_profile(descriptor),
                                    artifact=ref, kind=kind),
                        engineering_guardrails=(
                            _compact_pointer_guardrails('', prefix) if targeted_slice else ENGINEERING_GUARDRAILS
                        ),
                        selection=dict(pointers=[args.get('pointer', '')]))
        if (args.get('full') or 'pointer' in args) and not (prefix and has_explicit_pointer):
            response['value'] = _pointer(value, args.get('pointer', ''))
        elif isinstance(value, dict) and not (prefix and has_explicit_pointer):
            properties = value.get('properties', {})
            native = properties.get('parameters', {}).get('properties', properties)
            if kind in ('schema', 'native_schema'):
                if not targeted_slice:
                    response['sections'] = list(native)
                if not prefix:
                    overview = {}
                    for sec_key, sec_val in native.items():
                        if not isinstance(sec_val, dict):
                            continue
                        entry = {k: sec_val[k] for k in ('type', 'required', 'enum', 'const') if k in sec_val}
                        if isinstance(sec_val.get('properties'), dict):
                            entry['keys'] = list(sec_val['properties'])
                        elif isinstance(sec_val.get('items'), dict) and isinstance(sec_val['items'].get('properties'), dict):
                            entry['item_keys'] = list(sec_val['items']['properties'])
                        overview[sec_key] = entry
                    overview['starter_templates_available'] = list(UNIFIED_STARTER_TEMPLATES)
                    response['section_overview'] = overview
                    response['starter_templates'] = UNIFIED_STARTER_TEMPLATES
            elif kind in ('catalog', 'native_catalog'):
                if not targeted_slice:
                    response['sections'] = sorted({p['path'].split('.')[0] for p in value.get('parameters', [])})
            if 'semantic_constraints' in value and not targeted_slice:
                response['semantic_constraints'] = value['semantic_constraints']
        # rev08 publishes its executable checks as a JSON Schema annotation.
        # Expose that exact annotation; do not reconstruct rules in the host.
        parsed_rules: dict | None = None
        parsed_qref: dict | None = None
        if isinstance(value, dict) and kind in ('schema', 'native_schema'):
            native = value.get('properties', {}).get('parameters', value)
            annotation = native.get('$comment')
            if isinstance(annotation, str):
                try:
                    rules = json.loads(annotation)
                except ValueError:
                    pass  # Other releases may publish ordinary comment text.
                else:
                    if isinstance(rules, dict):
                        parsed_rules = rules
                        if isinstance(rules.get('quick_reference'), dict):
                            parsed_qref = rules['quick_reference']
                        if not targeted_slice:
                            pointer = '/properties/parameters/$comment' if native is not value else '/$comment'
                            response['published_rules'] = dict(pointer=pointer, value=rules)
                            if response.get('semantic_constraints') == rules.get('semantic_constraints'):
                                response.pop('semantic_constraints', None)
                            if parsed_qref is not None:
                                response['quick_reference'] = parsed_qref
        if prefix:
            response['selection']['parameter_path'] = prefix
            section_arg = prefix if section_pointer else (args.get('section') if not args.get('parameter_path') else None)
            resolved_upstream_section = False
            if (
                section_arg
                and kind in ('schema', 'native_schema')
                and (descriptor.get('solver', {}).get('id') == UNIFIED_SOLVER_ID or preprocessing_only())
                and hasattr(client, 'profile')
            ):
                try:
                    upstream_slice = client.profile(section=section_arg)
                except Exception:
                    upstream_slice = None
                if isinstance(upstream_slice, dict):
                    if targeted_slice and isinstance(upstream_slice.get('schema'), dict):
                        upstream_slice = {**upstream_slice, 'schema': _dedup_schema_slice(upstream_slice['schema'])}
                    response['value'] = upstream_slice
                    if not targeted_slice:
                        response['starter_templates'] = UNIFIED_STARTER_TEMPLATES
                    elif section_arg == 'coupled':
                        response['starter_templates'] = {
                            'recommended_workflow': UNIFIED_STARTER_TEMPLATES['recommended_workflow'],
                            'coupled_fsi_octree': UNIFIED_STARTER_TEMPLATES['coupled_fsi_octree'],
                        }
                    else:
                        response['starter_templates_available'] = list(UNIFIED_STARTER_TEMPLATES)
                    response['selection']['section'] = section_arg
                    response['selection']['uri'] = f'/solver/v1/profile?section={section_arg}'
                    response['selection']['pointers'] = [_section_pointer(section_arg)]
                    resolved_upstream_section = True
            if not resolved_upstream_section:
                if section_arg and kind in ('schema', 'native_schema'):
                    if not targeted_slice:
                        response['starter_templates'] = UNIFIED_STARTER_TEMPLATES
                    elif section_arg == 'coupled':
                        response['starter_templates'] = {
                            'recommended_workflow': UNIFIED_STARTER_TEMPLATES['recommended_workflow'],
                            'coupled_fsi_octree': UNIFIED_STARTER_TEMPLATES['coupled_fsi_octree'],
                        }
                    else:
                        response['starter_templates_available'] = list(UNIFIED_STARTER_TEMPLATES)
                if kind in ('catalog', 'native_catalog'):
                    canon_prefix = 'mpm' if prefix == 'solid' else prefix
                    matched = [(index, p) for index, p in enumerate(value.get('parameters', []))
                               if p['path'] == canon_prefix or p['path'].startswith(canon_prefix + '.') or p['path'].startswith(canon_prefix + '[')]
                    response['value'] = [p for _, p in matched]
                    response['selection']['pointers'] = ['/parameters/' + str(index) for index, _ in matched]
                elif kind in ('schema', 'native_schema') and prefix in ('udf', 'udf_sdk', 'quick_reference'):
                    qref = parsed_qref or (parsed_rules or {}).get('quick_reference', {})
                    if prefix in ('udf', 'udf_sdk') and isinstance(qref, dict):
                        udf_val = {}
                        if 'tier2_udf_sdk' in qref:
                            udf_val['tier2_udf_sdk'] = qref['tier2_udf_sdk']
                        if 'tier1_expressions' in qref:
                            udf_val['tier1_expressions'] = qref['tier1_expressions']
                        response['value'] = udf_val or qref
                    else:
                        response['value'] = qref
                    response['selection']['pointers'] = ['/$comment/quick_reference']
                elif kind in ('schema', 'native_schema') and prefix == 'summary':
                    native_root = value.get('properties', {}).get('parameters', value)
                    native_props = native_root.get('properties', {}) if isinstance(native_root, dict) else {}
                    response['value'] = dict(
                        solver=descriptor['solver'],
                        modes=['solid', 'fluid', 'coupled', 'rigid'],
                        top_level_sections=list(native_props),
                        required_top_level=list(native_root.get('required', [])) if isinstance(native_root, dict) else [],
                        semantic_constraints=value.get('semantic_constraints'),
                        quick_reference=parsed_qref,
                    )
                    response['selection']['section'] = 'summary'
                    response['selection']['pointers'] = ['/']
                elif kind in ('schema', 'native_schema') and prefix == 'solid':
                    native_root = value.get('properties', {}).get('parameters', value)
                    native_props = native_root.get('properties', {}) if isinstance(native_root, dict) else {}
                    if 'mpm' not in native_props:
                        raise ValueError('当前求解器 Schema 未定义 mpm/solid 模块。')
                    mpm_schema = _dedup_schema_slice(native_props['mpm']) if targeted_slice else native_props['mpm']
                    response['value'] = dict(
                        level='L1',
                        section='solid',
                        canonical_section='mpm',
                        required='mpm' in (native_root.get('required', ()) if isinstance(native_root, dict) else ()),
                        schema=mpm_schema,
                        parameter_aliases=dict(
                            mohr_coulomb=dict(
                                phi_deg=['friction_deg', 'friction_angle_deg'],
                                psi_deg=['dilation_deg', 'dilation_angle_deg'],
                                cohesion_pa=['cohesion'],
                                tensile_strength_pa=['tensile_strength'],
                            ),
                            drucker_prager=dict(
                                phi_deg=['friction_deg', 'friction_angle_deg'],
                                psi_deg=['dilation_deg', 'dilation_angle_deg'],
                                cohesion_pa=['cohesion'],
                                tensile_strength_pa=['tensile_strength'],
                            ),
                        ),
                    )
                    response['selection']['section'] = 'solid'
                    response['selection']['pointers'] = [_section_pointer('solid')]
                elif kind in ('schema', 'native_schema') and prefix == 'coupled':
                    native_root = value.get('properties', {}).get('parameters', value)
                    native_props = native_root.get('properties', {}) if isinstance(native_root, dict) else {}
                    coupled_keys = [k for k in ('grid', 'mpm', 'fluid', 'coupling', 'rigids', 'boundary', 'loads', 'time') if k in native_props]
                    response['value'] = dict(
                        level='L1',
                        section='coupled',
                        required_top_level=list(native_root.get('required', ['schema_version', 'grid', 'loads', 'time'])) if isinstance(native_root, dict) else ['schema_version', 'grid', 'loads', 'time'],
                        coupled_sections=coupled_keys,
                        octree_resolution_formula='h_root = lengths_m / cells; h_min = h_root / (2 ** max_level); healthy particle spacing target n_ppc_1d = h_min / d_p in [1.0, 5.0] (ideal ~2.0).',
                        schemas={
                            k: (_dedup_schema_slice(native_props[k]) if targeted_slice else native_props[k])
                            for k in coupled_keys
                        },
                        quick_reference=parsed_qref,
                    )
                    response['selection']['section'] = 'coupled'
                    response['selection']['pointers'] = [_section_pointer('coupled')]
                elif kind in ('schema', 'native_schema'):
                    part = value.get('properties', {}).get('parameters', value)
                    pointer = '/properties/parameters' if part is not value else ''
                    for key in prefix.split('.'):
                        while part.get('type') == 'array' and isinstance(part.get('items'), dict):
                            part = part['items']
                            pointer += '/items'
                        item_depth = 0
                        while key.endswith('[]'):
                            key = key[:-2]
                            item_depth += 1
                        if key not in part.get('properties', {}):
                            raise ValueError('该点分路径未定位到规则；完整文件及标准JSON pointer入口可用。')
                        part = part['properties'][key]
                        pointer += '/properties/' + key.replace('~', '~0').replace('/', '~1')
                        for _ in range(item_depth):
                            if part.get('type') != 'array' or not isinstance(part.get('items'), dict):
                                raise ValueError('该点分路径未定位到规则；完整文件及标准JSON pointer入口可用。')
                            part = part['items']
                            pointer += '/items'
                    response['value'] = _dedup_schema_slice(part) if (targeted_slice and section_arg) else part
                    response['selection']['pointers'] = [pointer]
                else:
                    raise ValueError('该目录使用JSON pointer定位项目，请读取完整文件或指定pointer。')
            if prefix == 'coupled' and kind in ('schema', 'native_schema') and isinstance(response.get('value'), dict):
                # The directory retains type and enum, but drops free-form descriptions.
                response['value'] = {
                    'density_basis': {'type': 'string', 'enum': ['mpm.material.density_kg_m3 = 干骨架表观密度 ρ_d=(1-n₀)ρ_s']},
                    **response['value'],
                }
            if targeted_slice and prefix not in ('udf', 'udf_sdk', 'quick_reference', 'summary', 'coupled'):
                sec_qref = _select_section_quick_reference(prefix, parsed_qref)
                if sec_qref:
                    val_obj = response.get('value')
                    if isinstance(val_obj, dict):
                        missing = {k: v for k, v in sec_qref.items() if k not in val_obj}
                        if missing:
                            response['section_guide'] = missing
                    else:
                        response['section_guide'] = sec_qref
        if has_explicit_pointer:
            if section_pointer:
                response['value'] = _pointer({'sections': {prefix: response['value']}}, raw_pointer)
                response['selection'].update(pointer=raw_pointer, pointers=[raw_pointer])
            elif prefix:
                resolved_val, resolved_ptr = _resolve_pointer_with_section_fallback(
                    response.get('value'), value, raw_pointer
                )
                response['value'] = resolved_val
                response['selection']['pointer'] = raw_pointer
                response['selection']['pointers'] = [resolved_ptr]
            is_comment_pointer = (
                raw_pointer in ('/$comment', '/properties/parameters/$comment')
                or raw_pointer.startswith(('/$comment/', '/properties/parameters/$comment/'))
            )
            if not is_comment_pointer and not args.get('full'):
                return dict(
                    ok=True,
                    path=str(path),
                    sha256=ref['sha256'],
                    selection=response['selection'],
                    value=response['value'],
                    engineering_guardrails=_compact_pointer_guardrails(raw_pointer, prefix),
                )
        if targeted_slice and 'value' in response:
            ordered = {
                'ok': response['ok'],
                'summary': response['summary'],
                'selection': response['selection'],
                'value': response['value'],
            }
            for k, v in response.items():
                if k not in ordered and v:
                    ordered[k] = v
            return ordered
        return response
    if name == 'register_solver_asset':
        return _register_solver_asset(root, client, state, args)
    if name == 'import_solver_case':
        return _import_solver_case(root, client, state, args, adapter)
    if name in {'validate_solver_input', 'create_model', 'run_simulation'}:
        result = _validate(
            root, client, state, args,
            save_source=name in {'create_model', 'run_simulation'},
            model=model,
        )
        if name == 'run_simulation' and result['ok']:
            submitted = _submit(root, client, state, {**args, 'validation_id': 'current'}, adapter)
            return {**submitted, **{key: value for key, value in result.items() if key.startswith('source_input_')}}
        return result
    if name in {'submit_solver_job', 'submit_job'}:
        return _submit(root, client, state, args, adapter)
    if name not in RESULT_READ_NAMES:
        job_id = _job(state, args)
    if name in {'get_solver_job', 'get_job_status'}:
        wait = float(args.get('wait_seconds', 0))
        if not 0 <= wait <= 30:
            raise ValueError('查询等待时间应在0至30秒之间。')
        deadline = time.monotonic() + wait
        while True:
            value = _checked_job(client, job_id)
            if value['status'] in TERMINAL or time.monotonic() >= deadline:
                break
            time.sleep(min(0.5, max(0, deadline - time.monotonic())))
        eq_summary = _format_equilibrium_job_summary(value)
        if source is not None:
            if args.get('follow_up') or args.get('cancel_follow_up'):
                raise ValueError('只读历史作业不能登记或撤回本对话的自动续办。')
            hist_summary = eq_summary or '已读取历史公共作业的真实状态；只读引用未取得作业修改权限。'
            return dict(ok=True, summary=hist_summary,
                        job=value, finished=value['status'] in TERMINAL, result_source=source,
                        job_link=f'tianix-job:mpm:{job_id}')
        saved = state['jobs'][job_id]
        events = sanitize_public_error_payload(client.events(job_id, saved.get('event_cursor', 0)))
        saved['event_cursor'] = max(saved.get('event_cursor', 0), events.get('next_seq') or 0)
        saved['status'] = value['status']
        saved['status_checked_at'] = time.time()
        _save(root, state)
        if value['status'] in {'failed', 'cancelled', 'interrupted'} and not args.get('follow_up'):
            _complete_in_turn_continuation(root, state, job_id)
        engineering.reconcile(root)
        status_summary = eq_summary or '已读取真实计算状态。'
        if value['status'] == 'cancel_requested':
            status_summary = '取消请求已受理，仍在等待终态。'
        elif value['status'] == 'queued':
            status_summary = '作业正在排队，请等待调度，无需重复提交。'
        if value['status'] == 'failed' and isinstance(value.get('error'), dict):
            err_msg = value['error'].get('message') or value['error'].get('summary')
            if isinstance(err_msg, str) and err_msg:
                status_summary = f'计算作业已失败：{sanitize_public_error_text(err_msg)}'
        return dict(ok=True, summary=status_summary, job=value, events=events,
                    follow_up=_follow_up(root, state, job_id, args),
                    finished=value['status'] in TERMINAL, job_link=f'tianix-job:mpm:{job_id}')
    if name in {'pause_solver_job', 'pause_job'}:
        value = client.command(job_id, 'pause')
        return dict(ok=True, summary='已请求在当前时间步边界保存断点并暂停计算。', job=value)
    if name in {'resume_solver_job', 'resume_job'}:
        value = client.command(job_id, 'resume')
        return dict(ok=True, summary='已从保存的断点恢复求解计算。', job=value)
    if name in {'cancel_solver_job', 'cancel_job'}:
        cmd = str(args.get('command') or 'cancel').strip().lower()
        if cmd == 'pause':
            value = client.command(job_id, 'pause')
            return dict(ok=True, summary='已请求在当前时间步边界保存断点并暂停计算。', job=value)
        if cmd == 'resume':
            value = client.command(job_id, 'resume')
            return dict(ok=True, summary='已从保存的断点恢复求解计算。', job=value)
        value = _checked_job(client, job_id, 'cancel')
        status = value['status']
        if status in {'cancel_requested', 'cancelled'}:
            _follow_up(root, state, job_id, dict(cancel_follow_up=True))
        state['jobs'][job_id].update(status=status, status_checked_at=time.time())
        _save(root, state)
        summary = {'cancelled': '作业已取消。', 'cancel_requested': '取消请求已受理，仍在等待终态。',
                   'failed': '作业已失败，请查看原始错误与公开诊断。', 'interrupted': '作业已中断。',
                   'succeeded': '作业已完成。'}.get(status, '已请求取消，请按真实终态确认是否停止。')
        return dict(ok=status not in {'failed', 'interrupted'}, summary=summary, job=value,
                    finished=status in TERMINAL)
    if name in {'get_solver_results', 'get_results'}:
        value, path = _manifest(root, client, state, job_id)
        if value.get('job_id') != job_id or (args.get('manifest_revision') and value.get('revision') != args['manifest_revision']):
            raise ValueError('结果作业或版本已变化，请从新版本第一页重新检索。')
        # A query's complete indices are read once, including sample pages.
        class IndexReader:
            def __init__(self): self.indices = {}
            def artifact_json(self, ref):
                key = (ref['artifact_id'], ref['sha256'])
                if key not in self.indices: self.indices[key] = client.artifact_json(ref)
                return self.indices[key]
        if args.get('query') in ('stats', 'probe', 'time_series'):
            from . import result_analytics
            analytics_out = result_analytics.execute_query(root, client, IndexReader(), value, args, source=source)
            if source is None and value.get('complete') is not False:
                _complete_in_turn_continuation(root, state, job_id)
            if source is not None:
                analytics_out['result_source'] = dict(
                    kind=source.get('kind'),
                    job_id=source.get('job_id'),
                    summary_path=source.get('summary_path'),
                    manifest_revision=source.get('manifest_revision'),
                )
            return analytics_out
        from . import display_sources, native_results
        display_options = dict(sources=[], issues=[])
        if any(str(item.get('display_name', '')).lower().endswith('.pvd') for item in value.get('artifacts', [])):
            display_index = root / '.particraft' / 'results' / native_results._hash(job_id)[:10] / value['revision'][:12] / 'dsi'
            display_options = display_sources.discover(client, value, display_index, native_results._asset)
        overview, page = _result_query(IndexReader(), value, args, display_options)
        complete = all(item['complete_index_resolved'] for item in overview)
        facts = []
        for item in overview:
            if item['complete_index_resolved']:
                last = item['last_sample']
                facts.append(str(item['dataset_id']) + '：完整样本' + str(item['sample_count']) + '个'
                             + ('，末样本' + last['id'] + '，坐标' + json.dumps(last['coordinates'], ensure_ascii=False) if last else '，无样本'))
            else:
                facts.append(str(item['dataset_id']) + '：完整样本索引未核对成功，未推断末样本')
        summary = ('已读取真实结果清单并核对本页数据集的完整样本索引。' if complete else '已读取并保留真实结果清单；本页部分完整样本索引未核对成功。')
        # Preserve the full manifest on disk and on explicit request. No
        # truncated list is presented as a complete manifest.
        snapshot = root / '.particraft' / 'result-manifests' / job_id / ('result-manifest-' + hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest() + '.json')
        atomic_json(snapshot, value)
        if source is None and value.get('complete') is not False:
            _complete_in_turn_continuation(root, state, job_id)
        header = {k: v for k, v in value.items() if k not in ('datasets', 'artifacts')}
        display_summary = dict(issues=display_options['issues'], sources=[
            {**{k: v for k, v in s.items() if k != 'samples'}, 'sample_count': len(s.get('samples', [])),
             'first_sample': (s.get('samples') or [None])[0], 'last_sample': (s.get('samples') or [None])[-1]}
            for s in display_options['sources']])
        usage_info = dict(
            source='公共ResultManifest与Sample的数据结构，不修改求解数据',
            index='dataset.sample_index.artifact引用完整索引；count为样本总数，inline可能只是前缀。',
            sample='sample.id为字符串；时间在sample.coordinates.time；资产引用在sample.representations[].artifact。',
            numeric='representation.format_id/format_version标识数字数据格式；artifact_id关联下载回执files[].path。',
        )
        return dict(ok=complete, summary=summary + '；'.join(facts), overview=overview, page=page,
                    manifest=value if args.get('full') else header, manifest_inline_complete=bool(args.get('full')),
                    counts=dict(datasets=len(value.get('datasets', [])), fields=sum(len(d.get('fields', [])) for d in value.get('datasets', [])),
                                artifacts=len(value.get('artifacts', []))),
                    path=str(snapshot), result_source=source, display_sources=display_options if args.get('full') else display_summary,
                    usage=usage_info)
    if name in {'show_solver_result', 'open_solver_result'}:
        return _show_result(root, args, client, job_id, source, adapter)
    if name == 'download_result':
        value, _ = _manifest(root, client, state, job_id)
        requested = args.get('artifact_id') or args.get('filename')
        refs = {r['artifact_id']: r for r in _references(value)}
        metadata = {item['artifact_id']: item for item in value.get('artifacts', [])}
        if requested in refs:
            candidates = [metadata.get(requested) or client.artifact(requested)]
        else:
            # Published artifact metadata is already in the manifest. Do not
            # make hundreds of per-frame HTTP requests just to find one CSV.
            candidates = [item for item in metadata.values() if requested in {item.get('display_name'), item.get('name')}]
            if not candidates:
                for artifact_id in refs.keys() - metadata.keys():
                    item = client.artifact(artifact_id)
                    if requested in {item.get('display_name'), item.get('name')}:
                        candidates.append(item)
        if not candidates:
            raise ValueError('当前结果清单没有该资产，请先读取真实清单。')
        if len({item.get('sha256') for item in candidates}) > 1:
            raise ValueError('同名结果包含不同内容，请使用清单中的资产ID选择版本。')
        chosen = candidates[0]
        downloaded = invoke(root, 'download_solver_artifacts', {**args, 'job_id': job_id,
                            'artifact_ids': [chosen['artifact_id']], '_legacy_id_folder': True}, adapter)
        from .server import _opened_result
        return {**_opened_result(Path(downloaded['files'][0]['path'])),
                **{k: downloaded[k] for k in ('job_id', 'manifest_revision', 'files', 'receipt_path')}}
    if name == 'download_solver_artifacts':
        requested = args.get('artifact_ids')
        if not isinstance(requested, list) or not requested or not all(isinstance(key, str) and key for key in requested):
            raise ValueError('请提供公开结果清单或作业诊断中的实际资产ID列表。')
        value, refs, metadata, origin = _download_references(root, client, state, job_id, requested)
        diagnostic_ids = {item['artifact_id'] for item in origin.get('diagnostic_artifacts', [])}
        receipt = root / '.particraft' / 'result-downloads' / (uuid4().hex + '.json')
        record = dict(job_id=job_id, manifest_revision=value.get('revision'), complete=False, files=[], **origin)
        atomic_json(receipt, record)
        try:
            for key in dict.fromkeys(requested):
                chosen = metadata.get(key) or client.artifact(key)
                expected = refs[key]['sha256']
                if chosen.get('sha256') != expected:
                    raise ValueError('资产元数据与当前结果清单的摘要不一致。')
                raw_rel = str(chosen.get('display_name') or chosen.get('name') or key).replace('\\', '/').lstrip('/')
                rel_parts = [part for part in raw_rel.split('/') if part not in {'', '.'}]
                if not rel_parts or any(part == '..' or ':' in part for part in rel_parts):
                    raise ValueError('结果资产没有有效文件名。')
                clean_rel = '/'.join(rel_parts)
                basename = rel_parts[-1]
                req_out_dir = str(args.get('output_dir') or '').strip().replace('\\', '/').strip('/')
                base_folder = contained(root, req_out_dir) if req_out_dir else contained(root, str(Path('results') / job_id))
                legacy_target = contained(contained(contained(root, str(Path('results') / job_id)), key), basename)
                target = legacy_target if (args.get('_legacy_id_folder') and not req_out_dir) else contained(base_folder, clean_rel)
                public_bytes = None
                published_sha = expected
                diagnostic_ref = key in diagnostic_ids or str(chosen.get('role') or '').endswith('diagnostic')
                suffix = target.suffix.lower()
                if suffix in ('.log', '.err') or (diagnostic_ref and suffix in ('.json', '.txt')):
                    public_bytes = _download_public_diagnostic(client, key, expected, suffix, target)
                    published_sha = hashlib.sha256(public_bytes).hexdigest()

                def verified(path):
                    if not path.is_file():
                        return False
                    with path.open('rb') as stream:
                        return hashlib.file_digest(stream, 'sha256').hexdigest() == published_sha
                if not req_out_dir and not target.exists() and verified(legacy_target):
                    target = legacy_target
                elif target.exists() and not verified(target):
                    # Keep any edited copy in place; never overwrite user analysis.
                    folder = target.parent
                    target = folder / (Path(basename).stem + '-' + published_sha[:12] + Path(basename).suffix)
                    if target.exists() and not verified(target):
                        target = folder / (uuid4().hex + '-' + basename)
                cached = verified(target)
                if not cached:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if public_bytes is None:
                        client.download_artifact(key, target, expected)
                    else:
                        atomic_bytes(target, public_bytes)
                if not verified(target):
                    raise ValueError('下载资产的完整字节摘要校验失败。')
                file_entry = dict(artifact_id=key, sha256=published_sha, path=str(target),
                                  display_name=chosen.get('display_name') or chosen.get('name'),
                                  size_bytes=target.stat().st_size, cached=cached)
                if published_sha != expected:
                    file_entry.update(sanitized=True, upstream_sha256=expected)
                record['files'].append(file_entry)
                atomic_json(receipt, record)
        except Exception as error:
            clean_err = sanitize_public_error_text(str(error))
            record['error'] = clean_err
            atomic_json(receipt, record)
            if isinstance(error, SolverIntegrationError):
                raise
            raise ValueError(f'批量下载未全部完成，已验证文件保留；来源记录：{receipt}。原因：{clean_err}') from error
        record['complete'] = True
        atomic_json(receipt, record)
        if source is None and value and value.get('complete') is not False:
            _complete_in_turn_continuation(root, state, job_id)
        return dict(ok=True, summary=f"已核对并保存{len(record['files'])}个真实求解资产。", **record, receipt_path=str(receipt))
    raise ValueError('未实现的公共求解操作。')
