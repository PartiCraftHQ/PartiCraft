import json

from tianix_solver_mcp import native_geometry, studio_engineering_context


def test_engineering_context_prefers_selection_and_flags_old_face_revision(tmp_path):
    root = tmp_path.resolve()
    base = native_geometry.provider_paths(root, 'native')
    base.mkdir(parents=True)
    features = [dict(name=f'Body{i}', label=f'Part {i}', shape_fingerprint=f'shape-{i}',
                     dimensions=[5, 10, 25], volume=1250,
                     parameters={'large': list(range(2000))}) for i in range(20)]
    document = dict(name='Model', saved_current=True, units='mm', sha256='published',
                    features=features)
    (base / 'document.json').write_text(json.dumps(dict(provider='native', revision=9,
        active_document='Model', documents=[document])), encoding='utf-8')
    selections = [
        dict(id='stale', document='Model', object='Body19', revision=8,
             source_sha256='published', subelements=['Face3']),
        dict(id='matching', document='Model', object='Body18', revision=9,
             source_sha256='published', subelements=['Face4']),
    ]
    (base / 'selected-references.json').write_text(json.dumps(dict(items=selections)),
                                                    encoding='utf-8')
    result = studio_engineering_context.read(root)
    assert result['active_document_info']['units'] == 'mm'
    assert result['object_count'] == 20
    assert len(result['objects']) == 8
    assert {obj['name'] for obj in result['objects'][:2]} == {'Body18', 'Body19'}
    assert result['objects'][0]['bounds_dimensions'] == [5, 10, 25]
    assert result['objects'][0]['volume'] == 1250
    assert not result['selected_references'][0]['matches_published_revision']
    assert result['selected_references'][1]['matches_published_revision']
    assert 'parameters' not in json.dumps(result)


def test_engineering_context_reports_absent_publication_without_starting_native_tools(tmp_path):
    result = studio_engineering_context.read(tmp_path)
    assert result['status'] == 'unavailable'
    assert result['document_count'] == result['object_count'] == 0
    assert not list(tmp_path.iterdir())


def test_engineering_context_does_not_call_pending_measurements_empty(tmp_path):
    root = tmp_path.resolve()
    base = native_geometry.provider_paths(root, 'native')
    base.mkdir(parents=True)
    (base / 'document.json').write_text(json.dumps(dict(provider='native',
        revision=9, active_document='Model', publication_state='synchronizing',
        documents=[dict(name='Model', inspection_pending=True)])), encoding='utf-8')
    result = studio_engineering_context.read(root)
    assert result['status'] == 'synchronizing'
    assert result['object_count'] is None
    assert result['objects'] == []
