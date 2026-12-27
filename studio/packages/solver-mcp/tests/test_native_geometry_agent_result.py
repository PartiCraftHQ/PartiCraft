"""MCP response size is independent of native API and authoritative state size."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

from tianix_solver_mcp import native_geometry as geometry
from tianix_solver_mcp import studio_mcp


def test_native_summary_keeps_current_outcome_without_duplicate_worker_telemetry(tmp_path):
    root, task_file, original = recorded_result(tmp_path, checkpoints=1)
    task = original['task']
    task.update(progress={'phase': {'code': 'completed'}, 'geometry_getters': ['repeated'] * 500},
                worker={'status': 'completed', 'files': [{'path': 'staged'}],
                        'stdout': task['stdout'], 'object_visibility': {'box': True}},
                model_publication={'state': 'published', 'files': [{'path': 'committed'}]})
    geometry.atomic_json(task_file, task)
    result = geometry.agent_result(original, directory=root)['task']
    assert result['progress'] == {'phase': {'code': 'completed'}}
    assert result['worker'] == {'status': 'completed'}
    assert result['model_publication'] == task['model_publication']
    assert json.loads(task_file.read_text(encoding='utf-8'))['worker'] == task['worker']


def test_automatic_native_snapshot_is_displayed_but_not_sent_to_model(tmp_path):
    from base64 import b64decode
    from tianix_solver_mcp.server import _tool_result

    root, _, original = recorded_result(tmp_path, checkpoints=1)
    captures = geometry.provider_paths(root, 'native') / 'captures'
    captures.mkdir()
    image = captures / 'real.png'
    image.write_bytes(b64decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aBYQAAAAASUVORK5CYII='))
    other = tmp_path / 'elsewhere.png'
    other.write_bytes(image.read_bytes())
    original['task']['geometry_snapshots'] = [
        {'status': 'saved', 'path': str(image)},
        {'status': 'saved', 'path': str(other)},
    ]
    payload = _tool_result(geometry.attach_task_snapshots(root, original))
    images = [block for block in payload['content'] if block['type'] == 'image']
    assert len(images) == 1
    assert images[0]['annotations'] == {'audience': ['user']}
    assert images[0]['_meta']['particraft/source_path'] == str(image.resolve())
    assert '_user_images' not in payload['structuredContent']


def test_native_summary_wire_receipt_counts_measurements_once(tmp_path):
    from tianix_solver_mcp.server import _tool_result

    root, task_file, original = recorded_result(tmp_path, checkpoints=1)
    original['task']['stdout'] = '记录真实测量结果。'
    original['engine']['native_diagnostic'] = 'a' * 4200
    result = geometry.agent_result(original, directory=root)
    payload = _tool_result(result, geometry_summary=True)
    wire_chars = sum(len(block['text']) for block in payload['content']) + len(
        json.dumps(payload['structuredContent'], ensure_ascii=False, separators=(',', ':')))
    assert wire_chars < 16_000
    assert payload['structuredContent']['task']['status'] == 'completed'
    assert payload['structuredContent']['task']['full_task_path'] == str(task_file)
    assert 'geometry_measurements' not in payload['structuredContent']
    model_details = json.loads(payload['content'][1]['text'])
    assert model_details['geometry_measurements'] == result['geometry_measurements']
    assert model_details['engine'] == result['engine']
    assert _tool_result(result)['structuredContent'] == result


def test_pending_native_publication_has_unknown_counts_and_keeps_committed_file_identity(tmp_path):
    root, _, original = recorded_result(tmp_path)
    document = original['document']
    document.update(publication_state='synchronizing', publication_task_id=original['task']['task_id'])
    info = document['documents'][0]
    info.pop('features')
    info.update(inspection_pending=True, publication_state='synchronizing')
    before = deepcopy(original)
    result = geometry.agent_result(original, directory=root)
    assert result['document']['feature_count'] is None
    assert result['document']['documents'][0]['feature_count'] is None
    assert result['document']['documents'][0]['sha256'] == info['sha256']
    assert result['delivery_state']['visible_shape_count'] is None
    assert result['delivery_state']['feature_count'] is None
    assert result['delivery_state']['current_vs_task_checkpoint'] == 'publication_pending'
    assert result['geometry_measurements']['object_count'] is None
    assert result['geometry_measurements']['complete'] is False
    assert '不是空模型' in result['delivery_state']['note']
    assert original == before


def recorded_result(tmp_path, *, provider='native', checkpoints=24):
    root = tmp_path / '当前项目'
    root.mkdir(exist_ok=True)
    task_id = 'cad-' + 'a' * 32
    features = [dict(name=f'Pocket{index}', label=f'通孔特征{index}', type='PartDesign::Pocket',
                     parents=['Body'], visible=index == 31, valid=True, volume=6869.0266447,
                     dimensions=[40, 20, 10], parameters={
                         'Length': 10, 'Radius': 6, 'Reversed': False,
                         'CustomExtensionProperty': {'material': '用户参数', 'values': list(range(24))},
                     }) for index in range(32)]
    documents = [dict(name='CurrentNativeName', label='带通孔底板',
                      path=str(root / 'models' / '底板.FCStd'), sha256='actual-file-digest',
                      units='mm', features=features, tip='Pocket31')]
    task_file = geometry.provider_paths(root, provider) / 'tasks' / f'{task_id}.json'
    log_file = task_file.parent.parent / 'logs' / f'{task_id}.log'
    stdout = '建模阶段输出\n' * 8192 + '末尾：实体有效，孔半径为6毫米。\n'
    log_file.parent.mkdir(parents=True, exist_ok=True)
    log_file.write_text(stdout, encoding='utf-8')
    task = dict(task_id=task_id, provider=provider, title='修改原通孔', status='completed',
                source_path=str(tmp_path / '已授权共享脚本.py'), created_at=1, started_at=2, completed_at=3,
                timings=dict(queued_seconds=1.0, script_seconds=.2, publication_seconds=.1,
                             save_seconds=.03, inspection_seconds=.02, total_seconds=1.3),
                stdout=stdout, log_path=str(log_file),
                checkpoints=[dict(revision=index + 1, label=f'实际阶段{index + 1}', time=index + .5,
                                  documents=deepcopy(documents), native_view_presented=True,
                                  native_view_capture=str(root / f'阶段-{index + 1}.png'),
                                  custom_metadata={'camera': [1, 2, 3], 'surface_verified': True})
                             for index in range(checkpoints)])
    geometry.atomic_json(task_file, task)
    reference = dict(id='real-native-reference', provider=provider, document='CurrentNativeName',
                     object='Pocket31', label='通孔特征31', revision=24, subelements=['Face7'],
                     source_path=documents[0]['path'], sha256='actual-file-digest', created_at=2.9)
    return root, task_file, dict(
        ok=True, summary='原生建模已完成。', task=task,
        engine=dict(provider='another-active-provider', pid=1234, runtime_id='shared-runtime',
                    active_directory=str(tmp_path / '另一个项目'), log_path=str(tmp_path / 'engine.log')),
        document=dict(provider=provider, revision=24, active_document='CurrentNativeName',
                      documents=documents, restored_document_names={'OldNativeName': 'CurrentNativeName'}),
        references=[reference], selected_references=[reference],
        future_extension_metadata={'unrestricted': {'keep': ['all', 'fields']}})


def test_summary_reduces_real_json_bytes_without_mutating_authoritative_geometry(tmp_path):
    root, task_file, original = recorded_result(tmp_path)
    before = deepcopy(original)
    task_bytes = task_file.read_bytes()
    result = geometry.agent_result(original, directory=root)

    full_bytes = len(json.dumps(original, ensure_ascii=False).encode('utf-8'))
    summary_bytes = len(json.dumps(result, ensure_ascii=False).encode('utf-8'))
    assert summary_bytes < full_bytes * .12
    assert original == before
    assert task_file.read_bytes() == task_bytes
    # Current source identity stays cheap; complete native parameters remain
    # available verbatim through full detail and the authoritative receipt.
    assert 'features' not in result['document']['documents'][0]
    assert result['document']['documents'][0]['feature_count'] == 32
    assert result['document']['restored_document_names'] == original['document']['restored_document_names']
    assert geometry.agent_result(original, 'full')['document'] is original['document']
    assert result['references'] == original['references']
    assert result['selected_references'] == original['selected_references']
    assert result['engine'] == original['engine']
    assert result['future_extension_metadata'] == original['future_extension_metadata']
    assert result['task']['timings'] == original['task']['timings']
    assert result['task']['source_path'] == original['task']['source_path']
    assert result['task']['full_task_path'] == str(task_file)
    assert result['task']['checkpoint_count'] == 24
    assert result['task']['checkpoint_documents_omitted'] is True
    for expected, actual in zip(original['task']['checkpoints'], result['task']['checkpoints']):
        assert 'documents' not in actual
        assert actual['document_snapshots_omitted'] is True
        assert actual['document_count'] == 1
        assert actual['feature_count'] == 32
        assert all(actual[key] == value for key, value in expected.items() if key != 'documents')


def test_delivery_state_distinguishes_historical_task_from_latest_visible_objects(tmp_path):
    root, _, original = recorded_result(tmp_path, checkpoints=2)
    original['document']['revision'] = 43
    original['document']['documents'][0]['features'][31].update(
        name='TerrainSolid', label='山地实体', dimensions=[1000, 1000, 313.276937])
    original['task']['checkpoints'][-1]['revision'] = 38
    before = deepcopy(original)
    state = geometry.agent_result(original, directory=root)['delivery_state']
    assert state['current_revision'] == 43
    assert state['task_checkpoint_revision'] == 38
    assert state['current_vs_task_checkpoint'] == 'different_revision'
    assert state['visible_shape_count'] == 1
    assert 'visible_shapes' not in state
    source = geometry.agent_result(original, 'full')['document']['documents'][0]
    assert source['features'][31]['name'] == 'TerrainSolid'
    assert source['features'][31]['dimensions'] == [1000, 1000, 313.276937]
    assert source['sha256'] == 'actual-file-digest'
    assert state['requirement_validation'] == 'not_inferred_from_script_status'
    assert 'detail=full' in state['note']
    assert original == before


def test_short_receipt_bounds_large_assembly_checkpoint_and_reference_collections(tmp_path):
    root, _, original = recorded_result(tmp_path, checkpoints=1)
    original['document']['documents'] = [dict(name=f'Doc{index}', features=[])
                                         for index in range(100)]
    original['document']['active_document'] = 'Doc99'
    original['task']['checkpoints'] = [dict(revision=index) for index in range(100)]
    original['references'] = [dict(id=f'ref-{index}') for index in range(100)]
    result = geometry.agent_result(original, directory=root)
    assert result['document']['document_count'] == 100
    assert result['document']['documents_omitted'] == 84
    assert result['document']['documents'][0]['name'] == 'Doc99'
    assert result['task']['checkpoint_count'] == 100
    assert result['task']['checkpoints_omitted'] == 76
    assert result['task']['checkpoints'][0]['revision'] == 0
    assert result['task']['checkpoints'][-1]['revision'] == 99
    assert result['references_count'] == 100 and len(result['references']) == 16
    assert len(original['task']['checkpoints']) == len(original['references']) == 100


def test_shared_file_conflict_uses_real_document_paths_not_object_suffixes(tmp_path):
    root, _, original = recorded_result(tmp_path, checkpoints=1)
    first = original['document']['documents'][0]
    first['features'][31]['name'] = 'LegitimatePattern001'
    second = deepcopy(first)
    second.update(name='DifferentNativeDocument', label='另一个未保存版本', sha256='later-file-digest')
    original['document']['documents'].append(second)
    state = geometry.agent_result(original, directory=root)['delivery_state']
    assert len(state['shared_file_conflicts']) == 1
    conflict = state['shared_file_conflicts'][0]
    assert {item['document'] for item in conflict['documents']} == {'CurrentNativeName', 'DifferentNativeDocument'}
    assert {item['file_sha256_at_publication'] for item in conflict['documents']} == {'actual-file-digest', 'later-file-digest'}
    original['document']['documents'].pop()
    assert geometry.agent_result(original)['delivery_state']['shared_file_conflicts'] == []


def test_queued_task_does_not_claim_existing_visible_state_is_its_result(tmp_path):
    root, _, original = recorded_result(tmp_path, checkpoints=0)
    original['task']['status'] = 'queued'
    state = geometry.agent_result(original, directory=root)['delivery_state']
    assert state['current_vs_task_checkpoint'] == 'task_not_yet_published'
    assert state['task_checkpoint_revision'] is None
    assert state['visible_shape_count'] == 1


def test_unicode_stdout_tail_has_explicit_size_and_real_full_log_path(tmp_path):
    root, task_file, original = recorded_result(tmp_path, checkpoints=1)
    result = geometry.agent_result(original, directory=root)
    task = result['task']
    assert task['stdout_truncated'] is True
    assert task['stdout_total_bytes'] == len(original['task']['stdout'].encode('utf-8'))
    assert task['stdout_retained_bytes'] == len(task['stdout'].encode('utf-8')) <= 8192
    assert original['task']['stdout'].endswith(task['stdout'])
    assert task['stdout'].endswith('末尾：实体有效，孔半径为6毫米。\n')
    assert '\ufffd' not in task['stdout']
    assert Path(task['stdout_log_path']).read_text(encoding='utf-8') == original['task']['stdout']
    assert json.loads(task_file.read_text(encoding='utf-8')) == original['task']


def test_old_task_stdout_points_to_existing_receipt_without_inventing_log_file(tmp_path):
    root, task_file, original = recorded_result(tmp_path, checkpoints=0)
    original['task'].pop('log_path')
    result = geometry.agent_result(original, directory=root)
    assert 'log_path' not in result['task']
    assert result['task']['stdout_log_path'] == str(task_file)
    assert result['task']['full_task_path'] == str(task_file)


def test_full_result_is_returned_verbatim_without_projection_or_file_lookup(tmp_path, monkeypatch):
    root, _, original = recorded_result(tmp_path, checkpoints=2)
    monkeypatch.setattr(geometry, 'provider_paths', lambda *_: pytest.fail('full must not locate or rewrite receipts'))
    assert geometry.agent_result(original, 'full', directory=root) is original
    assert geometry.agent_result(original, 'full') is original


def test_recovered_summary_full_path_points_to_terminal_wrapper_not_stale_project_receipt(tmp_path):
    root, project_receipt, original = recorded_result(tmp_path, checkpoints=2)
    original['task'].update(status='failed', receipt_error='project write denied', error='actual original failure')
    recovery = tmp_path / 'runtime/task-receipts' / project_receipt.name
    geometry.atomic_json(recovery, dict(directory=str(root), provider='native', task=deepcopy(original['task'])))
    original['task']['recovered_receipt_path'] = str(recovery)
    original['task'].pop('log_path')
    geometry.atomic_json(project_receipt, dict(task_id=original['task']['task_id'], status='running'))
    result = geometry.agent_result(original, directory=root)
    task = result['task']
    assert task['full_task_path'] == str(recovery)
    assert task['project_task_path'] == str(project_receipt)
    assert task['full_task_json_pointer'] == '/task'
    assert task['stdout_log_path'] == str(recovery)
    disk = json.loads(Path(task['full_task_path']).read_text(encoding='utf-8'))['task']
    assert disk['status'] == 'failed' and disk['error'] == 'actual original failure'
    assert disk['checkpoints'][0]['documents'] == original['task']['checkpoints'][0]['documents']
    assert geometry.agent_result(original, 'full', directory=root) is original
    assert json.loads(project_receipt.read_text(encoding='utf-8'))['status'] == 'running'


def test_complete_error_traceback_and_arbitrary_diagnostics_are_never_truncated(tmp_path):
    root, _, original = recorded_result(tmp_path, checkpoints=2)
    traceback = 'Traceback: 核对原生错误上下文\n' * 4096 + 'ValueError: actual native failure'
    original['ok'] = False
    original['task'].update(status='failed', error='真实原生失败', traceback=traceback,
                            diagnostic_detail={'exception_chain': ['NativeError', 'ExtensionError']})
    original['engine']['error'] = '原生恢复上下文诊断'
    result = geometry.agent_result(original, directory=root)
    assert result['ok'] is False
    assert result['task']['status'] == 'failed'
    assert result['task']['error'] == '真实原生失败'
    assert result['task']['traceback'] == traceback
    assert result['task']['diagnostic_detail'] == original['task']['diagnostic_detail']
    assert result['engine']['error'] == original['engine']['error']


def test_historical_provider_receipt_is_not_derived_from_active_engine_provider(tmp_path):
    root, task_file, original = recorded_result(tmp_path, provider='another-cad-native', checkpoints=1)
    geometry.atomic_json(geometry.paths(root) / 'current.json', {'provider': 'native'})
    result = geometry.agent_result(original, directory=root)
    assert result['task']['full_task_path'] == str(task_file)
    assert result['task']['provider'] == 'another-cad-native'


def test_legacy_receipt_without_provider_is_located_by_unique_task_identity(tmp_path):
    root, task_file, original = recorded_result(tmp_path, provider='legacy-cad', checkpoints=1)
    geometry.atomic_json(geometry.paths(root) / 'current.json', {'provider': 'native'})
    original['task'].pop('provider')
    result = geometry.agent_result(original, directory=root)
    assert result['task']['full_task_path'] == str(task_file)


def test_ambiguous_receipt_never_invents_a_full_task_path(tmp_path):
    root, _, original = recorded_result(tmp_path, provider='legacy-cad', checkpoints=1)
    original['task'].pop('provider')
    other = geometry.provider_paths(root, 'different-cad') / 'tasks' / f'{original["task"]["task_id"]}.json'
    geometry.atomic_json(other, original['task'])
    result = geometry.agent_result(original, directory=root)
    assert 'full_task_path' not in result['task']
    assert result['task']['stdout_log_path'] == original['task']['log_path']


def test_short_stdout_and_non_document_checkpoint_metadata_stay_exact():
    original = dict(ok=True, task=dict(task_id='cad-' + 'b' * 32, stdout='实体有效\n',
                                     checkpoints=[dict(revision=1, label='阶段', time=.1,
                                                       native_view_presented=False, plugin_note='保留')]))
    result = geometry.agent_result(original)
    assert result['task']['stdout'] == original['task']['stdout']
    assert 'stdout_truncated' not in result['task']
    assert result['task']['checkpoints'] == original['task']['checkpoints']
    assert 'checkpoint_documents_omitted' not in result['task']
    assert geometry.agent_result(dict(ok=True, task=None, document=None)) == dict(ok=True, task=None, document=None)


@pytest.mark.parametrize('detail', ['', 'compact', None, 1])
def test_unknown_detail_is_explicit(detail):
    with pytest.raises(ValueError, match='summary.*full'):
        geometry.agent_result({}, detail)


def test_sdk_task_result_default_remains_complete_after_summary_projection(tmp_path, monkeypatch):
    root, task_file, original = recorded_result(tmp_path, checkpoints=3)
    base = task_file.parent.parent
    geometry.atomic_json(geometry.paths(root) / 'current.json', {'provider': 'native', 'task_id': original['task']['task_id']})
    geometry.atomic_json(base / 'engine.json', dict(provider='native', pid=1234, status='ready'))
    geometry.atomic_json(base / 'document.json', original['document'])
    geometry.atomic_json(base / 'references.json', {'items': original['references']})
    geometry.atomic_json(base / 'selected-references.json', {'items': original['selected_references']})
    monkeypatch.setattr(geometry, 'engine_process_alive', lambda _: True)
    digest = hashlib.sha256(task_file.read_bytes()).hexdigest()
    first = geometry.task_result(root)
    assert first['task']['checkpoints'][0]['documents'] == original['task']['checkpoints'][0]['documents']
    geometry.agent_result(first, directory=root)
    assert geometry.task_result(root) == first
    assert geometry.agent_result(first, 'full', directory=root) is first
    assert hashlib.sha256(task_file.read_bytes()).hexdigest() == digest


@pytest.mark.parametrize('name', ['get_geometry_task', 'run_native_geometry'])
@pytest.mark.parametrize('detail', ['summary', 'full'])
def test_mcp_only_dispatch_projects_native_results_with_explicit_full_escape(tmp_path, monkeypatch, name, detail):
    root, task_file, original = recorded_result(tmp_path, checkpoints=2)
    monkeypatch.setattr(studio_mcp.shared, '_project_root', lambda: root)
    calls = []
    monkeypatch.setattr(geometry, 'run_task', lambda actual_root, args: (calls.append((actual_root, args)), original)[1])
    monkeypatch.setattr(geometry, 'task_result', lambda actual_root, task_id: (calls.append((actual_root, task_id)), original)[1])
    adapter = studio_mcp.StudioAdapter.__new__(studio_mcp.StudioAdapter)
    args = {'task_id': original['task']['task_id'], 'detail': detail}
    if name == 'run_native_geometry':
        args = {'source': 'arbitrary complete upstream Python', 'detail': detail}
    result = adapter.invoke(name, args)
    assert len(calls) == 1 and calls[0][0] == root
    if detail == 'full':
        assert result is original
    else:
        assert result['task']['full_task_path'] == str(task_file)
        assert 'documents' not in result['task']['checkpoints'][0]
        assert 'features' not in result['document']['documents'][0]
        assert result['document']['documents'][0]['feature_count'] == 32


@pytest.mark.parametrize('name', ['get_geometry_task', 'run_native_geometry'])
def test_mcp_rejects_invalid_response_detail_before_queuing_native_code(tmp_path, monkeypatch, name):
    monkeypatch.setattr(studio_mcp.shared, '_project_root', lambda: tmp_path)
    monkeypatch.setattr(geometry, 'run_task', lambda *_: pytest.fail('invalid detail must not queue a task'))
    monkeypatch.setattr(geometry, 'task_result', lambda *_: pytest.fail('invalid detail must not read another task'))
    adapter = studio_mcp.StudioAdapter.__new__(studio_mcp.StudioAdapter)
    with pytest.raises(ValueError, match='summary.*full'):
        adapter.invoke(name, {'detail': 'invented-format'})


def test_both_native_task_tools_advertise_summary_default_and_full_detail():
    tools = {name: schema for name, _, schema in studio_mcp.NATIVE_GEOMETRY_TOOLS}
    for name in ('run_native_geometry', 'get_geometry_task'):
        detail = tools[name]['properties']['detail']
        assert detail['enum'] == ['summary', 'full']
        assert detail['default'] == 'summary'
    assert 'source' in tools['run_native_geometry']['properties']
    assert 'source_path' in tools['run_native_geometry']['properties']
