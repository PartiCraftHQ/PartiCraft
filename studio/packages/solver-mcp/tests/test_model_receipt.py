import json

import pytest

from tianix_solver_mcp import model_receipt


def test_large_native_fields_are_paged_with_revision_and_exact_pointer(tmp_path, monkeypatch):
    document = dict(revision=8, active_document='Body', documents=[dict(name='Body', features=[
        {'name': f'Pocket{index}', 'original/data~': '诊断\t' * 10_000}
        for index in range(40)
    ])])
    monkeypatch.setattr(model_receipt.native_geometry, 'task_result', lambda *_: {'document': document})
    args = dict(source='document', pointer='/documents/0/features', limit=5)
    first = model_receipt.read(tmp_path, args)
    assert first['total_count'] == 40 and first['next_offset'] == 5
    assert first['items'][0]['pointer'] == '/documents/0/features/0'
    assert 'value' not in first['items'][0]
    assert len(json.dumps(first['items'], ensure_ascii=False).encode()) < model_receipt.PAGE_BYTES
    second = model_receipt.read(tmp_path, dict(args, offset=5, expected_revision=first['revision']))
    assert second['items'][0]['key'] == 5
    text = model_receipt.read(tmp_path, dict(args, pointer='/documents/0/features/0/original~1data~0'))
    assert text['text'] and text['next_offset'] < text['total_characters']
    assert len(json.dumps(text['text'], ensure_ascii=False).encode()) <= model_receipt.PAGE_BYTES
    assert text['text'] == document['documents'][0]['features'][0]['original/data~'][:text['next_offset']]
    with pytest.raises(ValueError, match='JSON pointer|当前版本'):
        model_receipt.read(tmp_path, dict(args, pointer='/documents/-1'))
    document['revision'] = 9
    stale = model_receipt.read(tmp_path, dict(args, offset=5, expected_revision=first['revision']))
    assert not stale['ok'] and stale['status'] == 'stale_revision' and 'items' not in stale


def test_discretization_only_reads_manifest_in_current_project(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    data = dict(schema_version='particraft-discretization/v1', units='m',
                grid=dict(cell_count=500_000, axes={'x': 'x_nodes.npy'}))
    path = root / 'manifest.json'
    path.write_text(json.dumps(data), encoding='utf-8')
    args = dict(source='discretization', manifest_path=path.name, pointer='/grid/axes/x')
    result = model_receipt.read(root, args)
    assert result['text'] == 'x_nodes.npy'
    assert result['identity']['path'] == str(path)
    with pytest.raises(ValueError, match='上一页'):
        model_receipt.read(root, dict(args, offset=1))
    outside = tmp_path / 'external.json'
    outside.write_text(json.dumps(data), encoding='utf-8')
    with pytest.raises(ValueError, match='当前对话'):
        model_receipt.read(root, dict(args, manifest_path=str(outside)))


def test_gmsh_group_detail_reports_exact_counts_without_inlining_grid_arrays(tmp_path):
    models = tmp_path / 'models'
    models.mkdir()
    mesh = dict(feature_revision='geometry-v4', units='mm', nodes=[[1, 0, 0, 0]], element_blocks=[],
                physical_groups=[dict(name='固定边界', node_tags=list(range(100_000)),
                                      element_tags=list(range(5_000)))])
    path = models / 'assembly.mesh.json'
    path.write_text(json.dumps(mesh), encoding='utf-8')
    args = dict(source='gmsh_mesh', manifest_path='models/assembly.mesh.json', pointer='/physical_groups')
    page = model_receipt.read(tmp_path, args)
    group = page['items'][0]
    assert group['identity'] == {'name': '固定边界'}
    assert group['counts'] == {'node_tags': 100_000, 'element_tags': 5_000}
    assert 'value' not in group
    tags = model_receipt.read(tmp_path, dict(args, pointer=group['pointer'] + '/node_tags'))
    assert tags['total_count'] == 100_000 and tags['next_offset'] == 12
    assert tags['items'][0] == {'key': 0, 'value': 0}
    assert page['identity']['feature_revision'] == 'geometry-v4'
