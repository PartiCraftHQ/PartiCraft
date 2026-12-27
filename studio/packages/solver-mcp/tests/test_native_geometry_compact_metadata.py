"""The default MCP status must not scale with assembly geometry payload size."""
from copy import deepcopy
import json

from test_native_geometry_agent_result import recorded_result
from tianix_solver_mcp import native_geometry as geometry


def large_assembly_result(tmp_path):
    root, receipt, result = recorded_result(tmp_path, checkpoints=3)
    features = result['document']['documents'][0]['features']
    prototype = deepcopy(features[-1])
    prototype['parameters']['LargeNativeExtensionData'] = list(range(256))
    result['document']['documents'][0]['features'] = [
        dict(deepcopy(prototype), name='AssemblyPart' + str(index)) for index in range(1401)
    ]
    return root, receipt, result


def test_summary_omits_current_features_and_duplicate_visible_shapes(tmp_path):
    root, _, original = large_assembly_result(tmp_path)
    before = deepcopy(original)
    result = geometry.agent_result(original, directory=root)
    current = result['document']['documents'][0]
    assert 'features' not in current
    assert current['feature_count'] == 1401
    assert current['feature_details_omitted'] is True
    assert current['path'] == original['document']['documents'][0]['path']
    assert current['sha256'] == original['document']['documents'][0]['sha256']
    assert 'visible_shapes' not in result['delivery_state']
    assert result['delivery_state']['visible_shape_count'] == 1401
    assert result['delivery_state']['object_details_available'] == 'get_geometry_task(detail="full")'
    assert original == before


def test_assembly_status_size_is_bounded_and_full_is_unchanged(tmp_path):
    root, _, original = large_assembly_result(tmp_path)
    result = geometry.agent_result(original, directory=root)
    assert len(json.dumps(result, ensure_ascii=False).encode('utf-8')) < 16000
    assert geometry.agent_result(original, 'full', directory=root) is original
    assert len(original['document']['documents'][0]['features']) == 1401


def test_partial_failed_task_keeps_artifact_and_phase_truth(tmp_path):
    root, _, original = recorded_result(tmp_path, checkpoints=1)
    original.update(ok=False)
    original['task'].update(status='failed', error='A diagnostic failed after import',
        phase='saving', operation='cad_import',
        operation_result={'status': 'imported', 'document': 'CurrentNativeName',
                          'created_count': 32, 'partial': True})
    result = geometry.agent_result(original, directory=root)
    assert result['ok'] is False
    assert result['task']['error'] == original['task']['error']
    assert result['task']['phase'] == 'saving'
    assert result['task']['operation_result'] == original['task']['operation_result']
    assert result['document']['documents'][0]['feature_count'] == 32


def test_empty_document_and_unknown_native_feature_fields_remain_available_in_full(tmp_path):
    root, _, original = recorded_result(tmp_path, checkpoints=1)
    original['document']['documents'].append({'name': 'Empty', 'features': []})
    summary = geometry.agent_result(original, directory=root)
    assert summary['document']['documents'][1]['feature_count'] == 0
    assert geometry.agent_result(original, 'full')['document'] == original['document']


def test_visible_count_uses_existing_geometry_facts_without_new_native_measurements(tmp_path):
    root, _, original = recorded_result(tmp_path, checkpoints=0)
    original['document']['documents'][0]['features'] = [
        {'name': 'VisibleBody', 'visible': True, 'faces': 6},
        {'name': 'HiddenBody', 'visible': False, 'faces': 6},
        {'name': 'VisibleContainer', 'visible': True},
        {'name': 'DatumPlane', 'visible': True, 'faces': 1,
         'physical_geometry': False, 'geometry_role': 'construction-reference'},
    ]
    summary = geometry.agent_result(original, directory=root)
    assert summary['document']['documents'][0]['feature_count'] == 4
    assert summary['delivery_state']['visible_shape_count'] == 1
