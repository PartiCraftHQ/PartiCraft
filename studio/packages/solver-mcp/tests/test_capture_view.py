import pytest

from tianix_solver_mcp.studio_mcp import StudioAdapter


def make_adapter(state, capture):
    adapter = StudioAdapter.__new__(StudioAdapter)
    adapter.workflow = lambda route='/read', **body: state if route == '/read' else capture
    return adapter


def result_state(frame=20):
    return {
        'geometryId': 'geometry-a',
        'resultView': {
            'jobId': 'job-a',
            'field': 'velocity_magnitude',
            'phase': 'all',
            'frame': frame,
        },
    }


def result_capture(frame=20):
    return {
        'data': 'aGVsbG8=',
        'mimeType': 'image/png',
        'width': 32,
        'height': 24,
        'view': {
            'kind': 'result',
            'geometryId': 'geometry-a',
            'jobId': 'job-a',
            'field': 'velocity_magnitude',
            'phase': 'all',
            'frame': str(frame),
        },
    }


def test_capture_view_rejects_stale_frame_metadata():
    adapter = make_adapter(result_state(20), result_capture(19))
    with pytest.raises(ValueError, match='发生变化'):
        adapter.capture_view({'kind': 'result'})


def test_capture_view_attaches_only_the_current_result_image():
    result = make_adapter(result_state(20), result_capture(20)).capture_view({'kind': 'result'})
    assert result['ok'] is True
    assert result['vision_context']['view']['frame'] == '20'
    assert result['_agent_image']['mimeType'] == 'image/png'


def test_capture_model_checks_geometry_ownership():
    state = {'geometryId': 'geometry-a'}
    capture = result_capture(20) | {'view': {'kind': 'model', 'geometryId': 'geometry-b'}}
    with pytest.raises(ValueError, match='不属于当前对话'):
        make_adapter(state, capture).capture_view({'kind': 'model'})


def test_capture_model_accepts_precision_cad_workspace_document(tmp_path, monkeypatch):
    import json
    from tianix_solver_mcp import server as shared

    cad_dir = tmp_path / '.particraft' / 'cad'
    cad_dir.mkdir(parents=True)
    doc_id = '4566da32-d248-4e7a-9456-b630b34215d5'
    (cad_dir / 'workspace-v1.json').write_text(
        json.dumps({'schema_version': 1, 'documents': {doc_id: {'id': doc_id}}, 'operations': {}, 'selection': None}),
        encoding='utf-8',
    )
    monkeypatch.setattr(shared, '_project_root', lambda: tmp_path)
    capture = result_capture(0) | {'view': {'kind': 'model', 'geometryId': doc_id}}
    result = make_adapter({}, capture).capture_view({'kind': 'model'})
    assert result['ok'] is True
    assert result['vision_context']['view']['geometryId'] == doc_id

    wrong = result_capture(0) | {'view': {'kind': 'model', 'geometryId': 'other-doc'}}
    with pytest.raises(ValueError, match='不属于当前对话'):
        make_adapter({}, wrong).capture_view({'kind': 'model'})
