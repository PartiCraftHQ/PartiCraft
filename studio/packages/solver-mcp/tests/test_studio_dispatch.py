"""Exercise dispatch into real geometry handlers; the software bridge is isolated."""
import ast
from types import SimpleNamespace

import numpy as np
import pytest
from tianix_solver_mcp import studio_mcp


def adapter_with_workflow(monkeypatch, tmp_path, *, backend='mpm'):
    adapter = studio_mcp.StudioAdapter.__new__(studio_mcp.StudioAdapter)
    events = []
    state = dict(mode='automatic', intentRevision=1, solver=dict(adapter=backend))

    def workflow(route='/read', **body):
        events.append((route, body))
        return dict(lease='owned-test-lease') if route == '/acquire' else state

    adapter.workflow = workflow
    monkeypatch.setattr(studio_mcp.shared, '_project_root', lambda: tmp_path)
    return adapter, events


@pytest.mark.parametrize('backend', ['mpm', 'abaqus'])
def test_conversation_lookup_uses_trusted_session_without_workflow_or_solver(monkeypatch, tmp_path, backend):
    from tianix_solver_mcp import conversation_assets
    adapter, events = adapter_with_workflow(monkeypatch, tmp_path, backend=backend)
    adapter.metadata = {'agent-session-id': 'trusted-desktop-session'}
    queried = []
    def find(root, session, query, limit):
        queried.append((root, session, query, limit))
        return dict(ok=True, conversations=[])
    monkeypatch.setattr(conversation_assets, 'find', find)
    assert adapter.invoke('find_project_conversations', {'query': '原方案'}) == dict(ok=True, conversations=[])
    assert queried == [(tmp_path, 'trusted-desktop-session', '原方案', 8)]
    assert events == []


def test_workflow_asset_discovery_includes_native_files_with_case_insensitive_extension(monkeypatch, tmp_path):
    from tianix_solver_mcp import request_intent
    adapter, _events = adapter_with_workflow(monkeypatch, tmp_path)
    adapter.metadata = {'agent-session-id': 'trusted-desktop-session'}
    adapter.user_intent = lambda _state: None
    monkeypatch.setattr(request_intent, 'human_requests', lambda *_args: [])
    models = tmp_path / 'models'
    models.mkdir()
    (models / '原生板.STEP').write_bytes(b'metadata-only fixture')
    result = adapter.invoke('get_workflow', {})
    assert result['project_assets'] == [str(studio_mcp.Path('models') / '原生板.STEP')]
    assert 'find_project_conversations' in result['related_conversation_lookup']


@pytest.mark.parametrize('backend', ['mpm', 'abaqus'])
def test_import_geometry_dispatches_native_without_solver_and_preserves_file_and_units(monkeypatch, tmp_path, backend):
    source = tmp_path / 'clamp.stl'
    content = (b'solid original\nfacet normal 0 0 1\nouter loop\n'
               b'vertex 0 0 0\nvertex 40 30 0\nvertex 0 0 20\n'
               b'endloop\nendfacet\nendsolid original\n')
    source.write_bytes(content)
    adapter, events = adapter_with_workflow(monkeypatch, tmp_path, backend=backend)
    queued = []
    def run_task(root, args):
        queued.append((root, args))
        return dict(ok=True, task=dict(task_id='isolated-queue', status='queued'))
    monkeypatch.setattr(studio_mcp.native_geometry, 'run_task', run_task)
    result = adapter.invoke('import_geometry', dict(geometry_path=str(source), title='原夹块', units='mm'))

    assert result['ok'] is True
    assert result['task']['status'] == 'queued'
    assert 'geometry_summary' not in result
    assert result['source_asset']['units'] == 'mm'
    assert 'next_step' not in result
    assert len(queued) == 1 and queued[0][0] == tmp_path
    assert '_native_import_request' in queued[0][1]['source']
    assert result['source_asset']['sha256'] in queued[0][1]['source']
    assert studio_mcp.Path(result['source_asset']['snapshot_path']).read_bytes() == content
    assert source.read_bytes() == content
    assert [e for e in events if e[0] != '/read'] == [
        ('/acquire', {'editing': True}), ('/release', {'lease': 'owned-test-lease'})]


def test_heightfield_dispatches_real_handler_with_editing_lease(monkeypatch, tmp_path):
    source = tmp_path / 'terrain.npz'
    np.savez(source, x=np.array([0., 10.]), y=np.array([0., 20.]),
             heights=np.array([[3., 4.], [5., 6.]]))
    original = source.read_bytes()
    adapter, events = adapter_with_workflow(monkeypatch, tmp_path)
    queued = []
    def run_task(root, args):
        queued.append((root, args))
        return dict(ok=True, task=dict(task_id='isolated-queue', status='queued'))
    monkeypatch.setattr(studio_mcp.native_geometry, 'run_task', run_task)
    result = adapter.invoke('create_heightfield_solid',
                            dict(heightfield_path='terrain.npz', base_z=0, title='地形', units='mm'))

    assert result['ok'] is True
    assert 'next_step' not in result
    assert result['task']['status'] == 'queued' and 'geometry_summary' not in result
    assert len(queued) == 1 and queued[0][0] == tmp_path
    assert studio_mcp.Path(result['source_asset']['snapshot_path']).read_bytes() == original
    assert "'base_z': 0" in queued[0][1]['source']
    assert source.read_bytes() == original
    assert [e for e in events if e[0] != '/read'] == [
        ('/acquire', {'editing': True}), ('/release', {'lease': 'owned-test-lease'})]


def test_native_job_status_dispatch_reaches_status_without_reading_results(monkeypatch, tmp_path):
    adapter, events = adapter_with_workflow(monkeypatch, tmp_path, backend='abaqus')
    queried = []

    def status(job_id):
        queried.append(job_id)
        return dict(message='actual solver state', status='running', elapsed_seconds=17.5)

    adapter.compute_client = lambda: SimpleNamespace(state=lambda: dict(job_id='owned-job'), status=status)
    result = adapter.invoke('get_job_status', dict(job_id='current'))

    assert result == dict(ok=True, summary='actual solver state', status='running', elapsed_seconds=17.5)
    assert queried == ['owned-job']
    assert events == [('/read', {})]


def test_legacy_job_status_dispatch_remains_read_only(monkeypatch, tmp_path):
    adapter, events = adapter_with_workflow(monkeypatch, tmp_path)
    # Isolate the retained legacy route; the public MPM route uses integration_tools.
    monkeypatch.setattr(studio_mcp.integration_tools, 'ALL_NAMES', set())
    queries = []
    adapter.get_job_status = lambda args: queries.append(args) or dict(ok=True, status='running')

    result = adapter.invoke('get_job_status', dict(job_id='current'))

    assert result == dict(ok=True, status='running')
    assert queries == [dict(job_id='current')]
    assert events == [('/read', {})]


@pytest.mark.parametrize('backend', ['mpm', 'abaqus'])
@pytest.mark.parametrize('name', ['transform_geometry', 'create_region', 'get_region',
                                 'show_region', 'prepare_particles', 'set_surface_boundary'])
def test_retired_geometry_routes_fail_before_solver_or_workflow_access(monkeypatch, tmp_path, backend, name):
    adapter, events = adapter_with_workflow(monkeypatch, tmp_path, backend=backend)
    with pytest.raises(ValueError, match='旧几何操作已退役'):
        adapter.invoke(name, {})
    assert events == []


def test_actual_discovery_removes_dead_routes_but_keeps_native_and_result_compatibility(monkeypatch):
    monkeypatch.delenv('PARTICRAFT_RUNTIME_ROOT', raising=False)
    path = studio_mcp.Path(studio_mcp.__file__)
    main = next(
        n
        for n in ast.parse(path.read_text(encoding='utf8')).body
        if isinstance(n, ast.FunctionDef) and n.name == 'main'
    )
    assembly = []
    for statement in main.body:
        if isinstance(statement, ast.While):
            break
        if (
            isinstance(statement, ast.Assign)
            and len(statement.targets) == 1
            and isinstance(statement.targets[0], ast.Name)
            and statement.targets[0].id == 'adapter'
        ):
            continue
        assembly.append(statement)
    namespace = dict(studio_mcp.__dict__)
    exec(compile(ast.Module(body=assembly, type_ignores=[]), str(path), 'exec'), namespace)
    registered = namespace['tools']
    tools = {name: contract for name, _description, contract in registered}
    # Check the public inventory as well as the count: duplicates must not be
    # hidden by the dict, and a new/dead registration needs explicit review.
    expected = {
        'input_and_compatibility': 'get_material_schema create_heightfield_solid import_geometry create_model submit_job run_simulation get_job_status get_results download_result',
        'view_and_workflow': 'set_result_view capture_view export_result_video get_result_export cancel_result_export plot_result_curve get_workflow find_project_conversations interpret_user_request request_decision',
        'compute': 'get_solver_capabilities inspect_cad_semantics create_abaqus_input create_fem_model check_abaqus_input inspect_abaqus_input edit_abaqus_input cancel_job',
        'native': 'set_motion_preview show_motion_preview get_geometry_environment import_native_geometry run_native_geometry get_geometry_task read_model_receipt get_engineering_context cancel_geometry_task set_workspace_mode',
        'python': 'run_project_python get_project_python_task cancel_project_python_task',
        'numeric': 'evaluate_numeric_expressions',
        'discretization': 'create_cartesian_grid fill_geometry_particles get_discretization_task resume_discretization_task cancel_discretization_task show_discretization',
        'public_solver': 'get_solver_profile register_solver_asset compose_solver_case import_solver_case validate_solver_input submit_solver_job get_solver_job cancel_solver_job get_solver_results inspect_project_image read_project_python_log download_solver_artifacts show_solver_result open_solver_result show_solver_input_preview',
        'engineering': 'get_engineering_state register_analysis_plan register_engineering_artifact',
        'environment': 'get_environment_capabilities configure_compute_environment configure_gpu_rendering',
    }
    if studio_mcp.precision_cad.available():
        expected['precision_cad'] = ' '.join(n for n, _, _ in studio_mcp.precision_cad.TOOL_DEFINITIONS)
    expected_names = {name for group in expected.values() for name in group.split()}
    assert len(registered) == len(tools) == len(expected_names)
    assert set(tools) == expected_names
    assert all(description and contract.get('type') == 'object' for _, description, contract in registered)
    assert not set(tools) & studio_mcp.RETIRED_GEOMETRY_TOOLS
    assert {'run_native_geometry', 'run_project_python', 'create_cartesian_grid',
            'fill_geometry_particles', 'import_geometry', 'create_heightfield_solid',
            'set_result_view', 'export_result_video', 'cancel_result_export', 'show_solver_result'} <= set(tools)
    for name in ('import_geometry', 'create_heightfield_solid'):
        assert tools[name]['properties']['units']['type'] == 'string'
        assert 'enum' not in tools[name]['properties']['units']
