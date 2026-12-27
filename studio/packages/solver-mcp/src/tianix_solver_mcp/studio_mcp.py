"""Studio MCP entry point and stable public tool registration."""
from __future__ import annotations

import sys
from pathlib import Path

from . import server as shared
from . import integration_tools, native_geometry, native_import
from . import engineering
from . import numeric_expressions
from . import precision_cad
from .compute_tools import COMPUTE_TOOLS
from . import discretization
from .studio_adapter import StudioAdapter
from .studio_tool_contracts import (
    unified_discovery,
    DISCRETIZATION_TOOLS,
    DISCRETIZATION_TOOL_NAMES,
    ENVIRONMENT_TOOLS,
    EXTRA_TOOLS,
    NATIVE_GEOMETRY_TOOLS,
    NATIVE_GEOMETRY_TOOL_NAMES,
    NUMERIC_TOOLS,
    PROJECT_PYTHON_TOOLS,
    PROJECT_PYTHON_TOOL_NAMES,
    RETIRED_GEOMETRY_TOOLS,
    SOLVER_INDEPENDENT_TOOL_NAMES,
    WEB_TOOLS,
    _AXIS_SCHEMA,
    schema,
)
# Compatibility exports for persisted feature-asset readers. Implementations
# belong to the corresponding domain module.
from .studio_mesh_manifest import (
    _abaqus_feature_set_name,
    _compound_partial_recompute_candidate,
    _feature_dependency_closure,
    _feature_mesh_change_impact,
    _feature_set_manifest,
    _merge_partial_compound_mesh,
    _mesh_manifest,
)
from .studio_mesh_worker import (
    _format_gmsh_worker_error,
    _run_gmsh_worker_for_graph,
    _write_ascii_msh,
)
from .studio_topology import (
    _topology_migration_candidates,
)
from .studio_abaqus_assets import (
    _ELEMENT_FACE_CORNERS,
    _MIRROR_REORIENTATION,
    _abaqus_element_records,
    _abaqus_instance_placement,
    _affine_bake_matrix,
    _affine_determinant,
    _apply_affine_point,
    _identity_affine_matrix,
    _inverse_rigid_transform,
    _is_identity_affine,
    _render_abaqus_part_asset,
    _render_abaqus_preview_deck,
    _reorient_mirrored_element,
    _reorient_mirrored_side,
)
from .studio_workflow_tools import parameter_summary

ABAQUS_FEM_TOOL_NAMES = frozenset({
    'create_abaqus_input',
    'edit_abaqus_input',
    'check_abaqus_input',
    'inspect_abaqus_input',
    'inspect_cad_semantics',
    'create_fem_model',
})


INDEPENDENT_PRUNED_TOOL_NAMES = frozenset({
    'create_model',
    'submit_job',
    'run_simulation',
    'get_job_status',
    'get_results',
    'download_result',
    'cancel_job',
    'interpret_user_request',
    'request_decision',
    'get_solver_capabilities',
    'set_motion_preview',
    'show_motion_preview',
    'register_analysis_plan',
    'register_engineering_artifact',
})


def main():
    from tianix_solver_sdk.integration import ensure_loopback_no_proxy
    ensure_loopback_no_proxy()
    adapter = StudioAdapter()
    overridden = {'run_geometry_simulation', *(name for name, _, _ in COMPUTE_TOOLS)}
    tools = [(name, description.replace('当前通用曲面内部粒子化及点输入求解仍未接通，不能承诺该地形已可直接求解。', '可通过 prepare_precision_cad_solver_assets 或 compose_solver_case 离散实体内部。'), contract) for name, description, contract in shared.TOOLS if name not in overridden]
    for name, _, contract in tools:
        if name in ('create_model', 'run_simulation'):
            contract['properties']['assumptions'] = {'type': 'array', 'items': {'type': 'string'}, 'description': '本次参数假设及依据。'}
    tools += [item for item in EXTRA_TOOLS if item[0] not in RETIRED_GEOMETRY_TOOLS] + COMPUTE_TOOLS + NATIVE_GEOMETRY_TOOLS + PROJECT_PYTHON_TOOLS + DISCRETIZATION_TOOLS + NUMERIC_TOOLS
    tools = integration_tools.tool_definitions(tools)
    tools += engineering.TOOLS
    if precision_cad.independent():
        unavailable = (
            NATIVE_GEOMETRY_TOOL_NAMES
            | (DISCRETIZATION_TOOL_NAMES - {'show_discretization'})
            | ABAQUS_FEM_TOOL_NAMES
            | native_import.NAMES
            | INDEPENDENT_PRUNED_TOOL_NAMES
        )
        tools = [item for item in tools if item[0] not in unavailable]
        for idx, (tool_name, tool_desc, tool_schema) in enumerate(tools):
            if tool_name == 'run_project_python':
                updated_schema = {
                    **tool_schema,
                    'properties': {
                        **tool_schema['properties'],
                        'wait_seconds': {**tool_schema['properties']['wait_seconds'], 'default': 15},
                    },
                }
                tools[idx] = (
                    tool_name,
                    '在项目目录运行完整 Python（内置 OCP、particraft_cad.sdk、particraft_plot、numpy/scipy/matplotlib/PIL，无文件沙箱）；建模可用 Scene.publish() 或 publish_parts(...) 发布，绘图用 particraft_plot 输出至 reports/；source/source_path 二选一。',
                    updated_schema,
                )
                break
        tools += WEB_TOOLS
    if precision_cad.available():
        tools += precision_cad.TOOL_DEFINITIONS
    tools += ENVIRONMENT_TOOLS
    tools = unified_discovery([item for item in tools if item[0] not in RETIRED_GEOMETRY_TOOLS])
    while True:
        request = shared._read_message(sys.stdin.buffer)
        if request is None: break
        identity = request.get('id'); method = request.get('method'); params = request.get('params') or {}
        try:
            if method == 'initialize': shared._reply(identity, {'protocolVersion': '2024-11-05', 'capabilities': {'tools': {}}, 'serverInfo': {'name': 'mpm-studio-tools', 'version': '2.0.0'}})
            elif method == 'notifications/initialized': continue
            elif method == 'tools/list': shared._reply(identity, {'tools': [{'name': n, 'description': d, 'inputSchema': s,
                **({'annotations': numeric_expressions.ANNOTATIONS} if n == numeric_expressions.TOOL_NAME else {})} for n,d,s in tools]})
            elif method == 'tools/call':
                adapter.metadata = params.get('_meta') or {}
                name = params['name']
                arguments = params.get('arguments') or {}
                adapter._current_tool = name
                try:
                    with adapter.conversation(adapter.metadata), precision_cad.wait_scope(adapter.metadata):
                        result = adapter.invoke(name, arguments)
                finally:
                    adapter._current_tool = None
                result = adapter.task_feedback(name, result)
                if not isinstance(result, dict) or result.get('ok') is not False:
                    adapter.tool_success(name)
                geometry_summary = name in ('run_native_geometry', 'get_geometry_task') and arguments.get('detail', 'summary') == 'summary'
                shared._reply(identity, shared._tool_result(result, geometry_summary=geometry_summary))
            elif identity is not None: shared._reply(identity, error={'code': -32601, 'message': 'Unknown method'})
        except Exception as exc:
            if method == 'tools/call':
                result = adapter.tool_failure_result(params.get('name', ''), params.get('arguments') or {}, exc)
            else:
                result = {'ok': False, 'summary': str(exc)}
            shared._reply(identity, shared._tool_result(result))


if __name__ == '__main__': main()
