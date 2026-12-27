"""Public result transport contracts; native visible acceptance is separate."""
import copy
import hashlib
import json
import io
from pathlib import Path
from types import SimpleNamespace

import pytest
import numpy as np

from tianix_solver_mcp import native_results as results


def encoded(value):
    return json.dumps(value).encode()


class PublicClient:
    def __init__(self, count=2):
        self.assets, self.previews, self.downloads = {}, [], []
        self.fields = [dict(id='water.position', label='water.position', components=['x', 'y', 'z'], unit='m', association=dict(spatial=True)),
                       dict(id='water.pressure', label='water.pressure', components=['value'], unit='Pa', association=dict(spatial=True))]
        self.samples = []
        for index in range(count):
            source = self.asset(b'original opaque NPZ bytes ' + str(index).encode())
            self.samples.append(dict(id='time:' + str(index), coordinates=dict(time=index / 100),
                field_ids=[f['id'] for f in self.fields], topology_revision='topology',
                representations=[dict(format_id='mpm.native.npz', format_version='1.0.0', artifact=source)]))
        self.dataset = dict(id='water', fields=self.fields, sample_index=dict(count=count, inline=self.samples[:128]))
        if count > 128:
            self.dataset['sample_index']['artifact'] = self.asset(encoded(dict(samples=self.samples)))
        self.manifest = dict(job_id='job-public', revision='a' * 64, datasets=[self.dataset])

    def asset(self, data):
        digest = hashlib.sha256(data).hexdigest()
        key = 'asset-' + str(len(self.assets))
        self.assets[key] = data
        return dict(artifact_id=key, sha256=digest)

    def protocol(self):
        return dict(limits=dict(max_preview_entities=200000, max_preview_bytes=8388608))

    def results(self, job_id, *, revision=None):
        assert job_id == 'job-public'
        assert revision in (None, self.manifest['revision'])
        return copy.deepcopy(self.manifest)

    def artifact_json(self, ref):
        data = self.assets[ref['artifact_id']]
        assert hashlib.sha256(data).hexdigest() == ref['sha256']
        return json.loads(data)

    def download_artifact(self, key, path, sha256):
        self.downloads.append(key)
        Path(path).write_bytes(self.assets[key])

    def preview(self, job_id, payload):
        assert job_id == 'job-public'
        self.previews.append(payload)
        cloud = dict(format='mpm.point-cloud.json', version='1.0.0', dataset_id='water',
            sample_id=payload['sample_id'], topology_revision='topology', entity_ids=[1, 2],
            positions=[[0., 0., 0.], [.01, .02, .03]],
            fields={'water.pressure': [20., 40.], 'water.position': [[0., 0., 0.], [.01, .02, .03]]},
            ranges={'water.pressure': dict(min=0., max=100.)})
        artifact = self.asset(encoded(cloud))
        return dict(dataset_id='water', sample_id=payload['sample_id'], source_count=100, display_count=2,
            manifest_revision=payload['preferences']['manifest_revision'],
            reduction=dict(method='uniform', range_scope='full', extrema_preserved=False),
            representation=dict(format_id='mpm.point-cloud.json', format_version='1.0.0', artifact=artifact))


@pytest.fixture(autouse=True)
def no_background_prefetch(monkeypatch):
    # No surrogate solver/CAD runs in unit tests; actual preview is separately
    # exercised against a real completed user-size calculation.
    monkeypatch.setattr(results, '_PREFETCH', SimpleNamespace(submit=lambda *_args: SimpleNamespace(done=lambda: False)))
    results._PENDING.clear()


def test_complete_large_index_uses_authoritative_asset():
    client = PublicClient(130)
    assert len(results.samples(client, client.dataset)) == 130
    del client.dataset['sample_index']['artifact']
    with pytest.raises(ValueError, match='完整样本索引'):
        results.samples(client, client.dataset)


def test_prepare_keeps_manifest_and_original_bytes_uses_public_preview(tmp_path):
    client = PublicClient()
    path, catalog, frame = results.prepare(tmp_path, dict(display_budget=100000), client, 'job-public')
    assert path.is_file() and catalog['selected_sample_id'] == 'time:1'
    assert catalog['selected_field_id'] == 'water.pressure'
    assert json.loads(Path(catalog['manifest_path']).read_text()) == client.manifest
    assert frame['preview']['source_count'] == 100 and frame['preview']['display_count'] == 2
    source = frame['source_assets'][0]
    assert Path(source['path']).read_bytes() == client.assets[source['artifact_id']]
    request = client.previews[0]
    assert request['accepted_formats'] == [dict(id='mpm.point-cloud.json', version='1.0.0')]
    assert request['budget'] == dict(max_entities=results.temporal_preview.safe_budget(client.dataset, 100000, 8388608), max_bytes=8388608)
    assert set(request['field_ids']) == {'water.position', 'water.pressure'}


def test_catalog_persists_frozen_result_provenance_without_current_cad_binding(tmp_path):
    client = PublicClient(1)
    client.manifest['provenance'] = dict(solver=dict(id='mpm', version='2.0.0', build='original'),
                                        profile=dict(id='mpm.explicit', version='2.0.0'))
    client.source = dict(read_only=True, job_id='job-public', workspace_id='original-workspace',
                         geometry_association='unbound', solver=client.manifest['provenance']['solver'])
    path, catalog, _ = results.prepare(tmp_path, dict(display_budget=100000), client, 'job-public')
    restored = json.loads(path.read_text(encoding='utf-8'))
    assert restored['source_provenance'] == client.manifest['provenance']
    assert restored['result_source'] == client.source
    assert restored['result_source']['geometry_association'] == 'unbound'
    assert restored['manifest_revision'] == catalog['manifest_revision']


def test_selecting_prefetched_frame_still_preserves_original_npz(tmp_path):
    client = PublicClient(1)
    frame = results._frame(client, 'job-public', client.dataset, client.samples[0], tmp_path, 100)
    assert not frame['source_assets']
    again = results._frame(client, 'job-public', client.dataset, client.samples[0], tmp_path, 100, save_source=True)
    assert len(client.previews) == 1 and len(again['source_assets']) == 1
    assert Path(again['source_assets'][0]['path']).read_bytes().startswith(b'original opaque NPZ')


def test_public_contact_scene_and_actual_poses_reach_selected_and_prefetched_frames(tmp_path):
    client = PublicClient(2)
    scene = dict(version='1.0.0', units='SI', frame_pose_keys=['body_center', 'rigid_rotation'],
        bodies=[dict(body_id=1, name='jaw', type='rigid', motion='kinematic',
                     local_geometry_center_m=[1.,2.,3.], initial_translation_m=[99.,99.,99.],
                     geometry=dict(shape='box',bounds=[0.,0.,0.,2.,4.,6.]))])
    scene_asset = client.asset(encoded(scene))
    client.manifest['artifacts'] = [dict(**scene_asset, display_name='geometry_scene.json')]
    for index, sample in enumerate(client.samples):
        stream = io.BytesIO()
        np.savez_compressed(stream, time=index/100, body_names=np.array(['soft','jaw']),
            body_center=np.array([[0.,0.,0.],[4.,5.,6.+index]]), rigid_rotation=np.tile(np.eye(3),(2,1,1)))
        sample['representations'][0]['artifact'] = client.asset(stream.getvalue())
    _, catalog, frame = results.prepare(tmp_path, dict(display_budget=100000), client, 'job-public')
    assert catalog['rigid_scene']['items'][0]['local_center_m'] == [1.,2.,3.]
    assert frame['rigid_poses'][0]['center_m'] == [4.,5.,7.]
    assert Path(frame['source_assets'][0]['path']).is_file()
    directory = Path(catalog['manifest_path']).parent
    results._prefetch(client, 'job-public', client.dataset, [client.samples[0]], directory,
                      catalog['display_budget'], 8388608, catalog['rigid_scene'])
    first = json.loads(Path(catalog['samples'][0]['cache_path']).read_text())
    assert first['status'] == 'ready' and first['rigid_poses'][0]['center_m'] == [4.,5.,6.]
    assert first['source_assets'] == []
    assert not list((directory/'pose-downloads').glob('*'))


def test_display_limits_do_not_change_source_count_or_manifest(tmp_path):
    client = PublicClient(1)
    _, catalog, frame = results.prepare(tmp_path, dict(display_budget=10000000), client, 'job-public')
    assert catalog['requested_display_budget'] == 10000000
    assert catalog['display_budget'] == results.temporal_preview.safe_budget(client.dataset, 200000, 8388608)
    assert frame['preview']['source_count'] == 100
    assert client.manifest['datasets'][0]['sample_index']['count'] == 1


@pytest.mark.parametrize('args', [dict(field_id='missing'), dict(frame_index=-1), dict(display_budget=True), dict(sample_id='missing')])
def test_invalid_selection_is_not_replaced(tmp_path, args):
    client = PublicClient()
    with pytest.raises(ValueError):
        results.prepare(tmp_path, args, client, 'job-public')
    assert not client.previews


def test_hash_mismatch_is_never_displayed(tmp_path):
    client = PublicClient(1)
    with pytest.raises(ValueError, match='摘要不匹配'):
        results._asset(client, dict(artifact_id='asset-0', sha256='0' * 64), tmp_path, '.npz')


def test_show_never_sends_unknown_command_to_old_live_engine(tmp_path, monkeypatch):
    client = PublicClient(1)
    monkeypatch.setattr(results.native_geometry, 'start_engine', lambda _root: dict(pid=99, status='ready'))
    value = results.show(tmp_path, dict(wait_seconds=0, display_budget=100000), client, 'job-public')
    assert not value['ok'] and Path(value['catalog_path']).is_file()
    assert not list(tmp_path.rglob('commands/*.json'))


def shared_result_runtime(tmp_path, monkeypatch):
    root, previous, runtime = (tmp_path / name for name in ('empty-result-chat', 'previous-model-chat', 'shared-runtime'))
    root.mkdir()
    previous.mkdir()
    engine = dict(provider='native', pid=99, status='ready', runtime_id='actual-runtime',
                  runtime_base=str(runtime), active_directory=str(previous), context_generation=1,
                  result_viewer=True)
    base = results.native_geometry.provider_paths(root, 'native')
    results.native_geometry.atomic_json(runtime / 'engine.json', engine)
    results.native_geometry.atomic_json(runtime / 'projects.json', dict(items=[str(previous), str(root)]))
    results.native_geometry.atomic_json(runtime / 'control.json', dict(directory=str(previous), visible=True, request_id='previous-view'))
    results.native_geometry.atomic_json(base / 'engine.json', engine)
    monkeypatch.setattr(results.native_geometry, 'start_engine', lambda _root: dict(engine))
    monkeypatch.setattr(results.native_geometry, 'engine_process_alive', lambda state: state.get('pid') == 99 and state.get('runtime_id') == 'actual-runtime')
    return root, previous, runtime, base, engine


def test_show_activates_empty_chat_before_queuing_results_without_a_cad_task(tmp_path, monkeypatch):
    root, previous, runtime, base, engine = shared_result_runtime(tmp_path, monkeypatch)
    write = results.native_geometry.atomic_json
    transitions = []
    def bridge_tick(_delay):
        control = results.native_geometry.read_json(runtime / 'control.json')
        if control.get('directory') == str(root) and control.get('reload'):
            transitions.append(control)
            write(runtime / 'engine.json', dict(engine, active_directory=str(root), context_generation=2))
    def queue(path, value):
        if path.parent == base / 'commands':
            physical = results.native_geometry.read_json(runtime / 'engine.json')
            assert physical['active_directory'] == str(root), 'inactive project queue has no native consumer'
            assert value['action'] == 'load_results'
            request = results.native_geometry.read_json(base / 'result-request.json')
            applied = dict(request, ok=True, available=True, enabled=True, pending=False)
            write(base / 'command-results' / path.name, applied)
            write(base / 'result-state.json', applied)
        write(path, value)
    monkeypatch.setattr(results.native_geometry, 'atomic_json', queue)
    monkeypatch.setattr(results.time, 'sleep', bridge_tick)
    value = results.show(root, dict(wait_seconds=.2, display_budget=100000), PublicClient(1), 'job-public')
    assert value['ok'] and not value.get('pending')
    assert len(transitions) == 1 and transitions[0]['visible'] is False
    assert not list(root.rglob('tasks/*.json')) and not (root / 'models').exists()
    assert not list(previous.rglob('commands/*.json'))
    assert not (base / 'host.json').exists(), 'native window ownership stays with the authenticated desktop'


def test_show_does_not_queue_load_into_pending_inactive_context(tmp_path, monkeypatch):
    root, previous, runtime, base, engine = shared_result_runtime(tmp_path, monkeypatch)
    value = results.show(root, dict(wait_seconds=0, display_budget=100000), PublicClient(1), 'job-public')
    assert value.get('pending') and value.get('display_requested') is False
    assert value.get('context_request_id')
    assert not list((base / 'commands').glob('*.json'))
    assert results.native_geometry.read_json(runtime / 'engine.json')['active_directory'] == str(previous)


def test_result_context_already_active_keeps_existing_desktop_control(tmp_path, monkeypatch):
    root, _, runtime, _, engine = shared_result_runtime(tmp_path, monkeypatch)
    active = dict(engine, active_directory=str(root))
    results.native_geometry.atomic_json(runtime / 'engine.json', active)
    before = (runtime / 'control.json').read_bytes()
    actual, issue = results._activate_result_context(root, engine, results.time.monotonic())
    assert actual == active and issue is None
    assert (runtime / 'control.json').read_bytes() == before


def test_result_context_quit_preserves_exit_request_without_queuing_load(tmp_path, monkeypatch):
    root, _, runtime, base, _ = shared_result_runtime(tmp_path, monkeypatch)
    results.native_geometry.atomic_json(runtime / 'control.json', dict(quit=True, request_id='actual-quit'))
    before = (runtime / 'control.json').read_bytes()
    value = results.show(root, dict(wait_seconds=.2, display_budget=100000), PublicClient(1), 'job-public')
    assert not value['ok'] and value['reason'] == 'native_quitting'
    assert (runtime / 'control.json').read_bytes() == before
    assert not list((base / 'commands').glob('*.json'))


def test_newer_context_request_supersedes_old_result_show(tmp_path, monkeypatch):
    root, previous, runtime, base, _ = shared_result_runtime(tmp_path, monkeypatch)
    def newer_navigation(_delay):
        results.native_geometry.atomic_json(runtime / 'control.json', dict(
            directory=str(previous), visible=True, request_id='newer-user-navigation'))
    monkeypatch.setattr(results.time, 'sleep', newer_navigation)
    value = results.show(root, dict(wait_seconds=.2, display_budget=100000), PublicClient(1), 'job-public')
    assert value['ok'] and value['status'] == 'superseded' and value['display_requested'] is False
    assert not list((base / 'commands').glob('*.json'))
    assert results.native_geometry.read_json(runtime / 'control.json')['request_id'] == 'newer-user-navigation'


def test_native_restore_error_does_not_queue_result_in_another_chat(tmp_path, monkeypatch):
    root, _, runtime, base, engine = shared_result_runtime(tmp_path, monkeypatch)
    def restore_fails(_delay):
        results.native_geometry.atomic_json(runtime / 'engine.json', dict(
            engine, status='error', error='actual native save failed'))
    monkeypatch.setattr(results.time, 'sleep', restore_fails)
    value = results.show(root, dict(wait_seconds=.2, display_budget=100000), PublicClient(1), 'job-public')
    assert not value['ok'] and value['reason'] == 'native_context_restore_failed'
    assert value['error'] == 'actual native save failed'
    assert not list((base / 'commands').glob('*.json'))


def test_context_activation_rejects_replaced_process_identity(tmp_path, monkeypatch):
    root, _, runtime, base, engine = shared_result_runtime(tmp_path, monkeypatch)
    def new_process(_delay):
        results.native_geometry.atomic_json(runtime / 'engine.json', dict(engine, pid=100))
    monkeypatch.setattr(results.time, 'sleep', new_process)
    with pytest.raises(ValueError, match='运行进程已变化'):
        results.show(root, dict(wait_seconds=.2, display_budget=100000), PublicClient(1), 'job-public')
    assert not list((base / 'commands').glob('*.json'))


def test_context_activation_requires_actual_registered_project(tmp_path, monkeypatch):
    root, previous, runtime, base, _ = shared_result_runtime(tmp_path, monkeypatch)
    results.native_geometry.atomic_json(runtime / 'projects.json', dict(items=[str(previous)]))
    before = (runtime / 'control.json').read_bytes()
    with pytest.raises(ValueError, match='未注册当前对话'):
        results.show(root, dict(wait_seconds=.2, display_budget=100000), PublicClient(1), 'job-public')
    assert (runtime / 'control.json').read_bytes() == before
    assert not list((base / 'commands').glob('*.json'))


def test_active_requires_applied_current_live_runtime(tmp_path, monkeypatch):
    base = results.native_geometry.provider_paths(tmp_path, 'native')
    engine = dict(pid=99, runtime_id='runtime', active_directory=str(tmp_path))
    state = dict(available=True, enabled=True, sample_id='real-frame', directory=str(tmp_path), runtime_id='runtime', pid=99)
    results.native_geometry.atomic_json(base / 'engine.json', engine)
    results.native_geometry.atomic_json(base / 'result-state.json', state)
    monkeypatch.setattr(results.native_geometry, 'engine_process_alive', lambda current: current.get('pid') == 99)
    assert results.active(tmp_path)['sample_id'] == 'real-frame'
    for change in (dict(enabled=False), dict(sample_id=None), dict(error='failed'), dict(runtime_id='old'), dict(pid=1), dict(directory=str(tmp_path / 'other'))):
        results.native_geometry.atomic_json(base / 'result-state.json', dict(state, **change))
        assert results.active(tmp_path) is None


def test_reused_live_pid_cannot_activate_stale_result_capture_or_export(tmp_path, monkeypatch):
    base = results.native_geometry.provider_paths(tmp_path, 'native')
    engine = dict(pid=99, runtime_id='old-runtime', provider='native', active_directory=str(tmp_path))
    state = dict(available=True, enabled=True, sample_id='old-frame', directory=str(tmp_path),
                 runtime_id='old-runtime', pid=99)
    results.native_geometry.atomic_json(base / 'engine.json', engine)
    results.native_geometry.atomic_json(base / 'result-state.json', state)
    monkeypatch.setattr(results.native_geometry, 'process_alive', lambda pid: True)
    checked = []
    monkeypatch.setattr(results.native_geometry, 'engine_process_alive', lambda current: checked.append(current) or False)
    assert results.active(tmp_path) is None
    assert checked == [engine]
    with pytest.raises(ValueError, match='真实计算结果'):
        results.export_video(tmp_path, dict(format='mp4'))
    assert not list(base.glob('commands/*.json'))


def test_wait_validation_precedes_network_or_native_mutation(tmp_path):
    with pytest.raises(ValueError):
        results.show(tmp_path, dict(wait_seconds=float('nan')), None, 'job-public')
    assert not list(tmp_path.iterdir())


def test_unified_catalog_preserves_explicit_selection_and_separates_caches(tmp_path):
    client = PublicClient(1)
    client.manifest['solver'] = dict(id='mpm.unified.implicit')
    client.fields.append(dict(client.fields[1], id='water.mass'))
    client.samples[0]['field_ids'].append('water.mass')
    before = copy.deepcopy(client.manifest)
    default, catalog, _ = results.prepare(tmp_path, dict(display_budget=10), client, 'job-public')
    assert 'water.mass' not in client.previews[-1]['field_ids']
    assert catalog['available_fields'] == client.fields
    assert catalog['samples'][0]['available_field_ids'] == client.samples[0]['field_ids']
    explicit, selected, _ = results.prepare(tmp_path, dict(display_budget=10, field_id='water.mass'), client, 'job-public')
    assert 'water.mass' in client.previews[-1]['field_ids']
    assert selected['selected_field_id'] == 'water.mass' and default.parent != explicit.parent
    assert client.manifest == before
    assert results.prepare(tmp_path, dict(display_budget=10), client, 'job-public')[0] == default


def test_unified_rigid_defaults_and_explicit_contact():
    keys = ['contact_normal_force', 'velocity', 'displacement', 'fluid_contact_tangent_force']
    dataset = dict(id='rigid_surface', fields=[dict(id=k) for k in keys])
    for requested in (None, keys[0], keys[-1]):
        fields = results._display_fields(dataset, requested, 'mpm.unified.implicit')
        assert [f['id'] for f in fields] == [k for k in keys if k in ('velocity', 'displacement', requested)]
    assert results._display_fields(dataset, None, 'other') == dataset['fields']


def test_output_guidance_preserves_supplied_options():
    from tianix_solver_mcp import integration_tools as tools
    from tianix_solver_mcp.prepared_input import load_public_unified_case_schema
    schemas = {name: spec['properties'] for name, _, spec in tools.TOOLS}
    compose = schemas['compose_solver_case']['output']
    validate = schemas['validate_solver_input']['parameters']['properties']['output']
    assert compose['description'] == validate['description']
    assert all(key in compose['description'] for key in load_public_unified_case_schema()['properties']['output']['properties'])
    assert 'every_steps' in compose['description'] and '省略或 true' in compose['description']
    for raw in ({'frame_count': 2, 'csv_history': False}, {'frame_count': 3, 'csv_history': False},
                {'every_steps': 4}, {'time_interval': 0.01}):
        merged = tools._compose_output({'output': raw})
        assert all(merged[k] == v for k, v in raw.items())
