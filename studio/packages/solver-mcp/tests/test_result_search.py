"""Complete-index pagination, original bytes, and bounded result discovery."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tianix_solver_mcp import integration_tools as tools
from test_integration_tools import setup, complete_result_index  # noqa: F401


def test_thousand_artifacts_and_history_do_not_bury_spatial_fields(complete_result_index):
    root, _, manifest, _, _ = complete_result_index
    manifest['datasets'][0].update(phase='water', fields=[dict(id='water.pressure', unit='Pa', association={'spatial': True})])
    manifest['datasets'].insert(0, dict(id='history', fields=[dict(id='history.' + str(i)) for i in range(1500)],
                                      sample_index=dict(count=0, inline=[])))
    manifest['artifacts'] = [dict(artifact_id='asset-' + str(i), role='image' if i % 2 else 'table',
                                  display_name=str(i) + '.png') for i in range(1010)]
    before = deepcopy(manifest)
    result = tools.invoke(root, 'get_solver_results', {})
    assert result['overview'][0]['dataset_id'] == result['page']['items'][0]['id'] == 'solid'
    assert result['counts'] == dict(datasets=2, fields=1501, artifacts=1010)
    assert not result['manifest_inline_complete']
    assert len(json.dumps(result)) < 9000
    assert json.loads(Path(result['path']).read_text('utf8')) == before == manifest
    seen, offset = [], 0
    while offset is not None:
        page = tools.invoke(root, 'get_solver_results', dict(query='artifacts', role='image', offset=offset, limit=73,
                                                         manifest_revision=manifest['revision']))['page']
        assert page['total_count'] == page['matched_count'] == 505
        seen += [item['artifact_id'] for item in page['items']]
        offset = page['next_offset']
    assert seen == [a['artifact_id'] for a in before['artifacts'] if a['role'] == 'image']
    fields = tools.invoke(root, 'get_solver_results', dict(query='fields', phase='water'))['page']
    assert fields['items'] == [dict(dataset_id='solid', field=before['datasets'][1]['fields'][0])]
    assert tools.invoke(root, 'get_solver_results', dict(full=True))['manifest'] == before


@pytest.mark.parametrize('count', [200, 1201])
def test_complete_sample_pages_preserve_original_saved_time_and_asset(complete_result_index, count):
    root, _, manifest, payloads, reads = complete_result_index
    document = json.loads(payloads['asset-complete-index'])
    if count != 200:
        document['samples'] = [dict(id='saved-' + str(i), coordinates={'time': i * .95 / (count - 1)}) for i in range(count)]
    for i, sample in enumerate(document['samples']):
        sample['representations'] = [dict(format_id='raw', artifact=dict(artifact_id='raw-' + str(i), sha256='a'*64))]
    raw = json.dumps(document).encode()
    payloads['asset-complete-index'] = raw
    manifest['datasets'][0]['sample_index']['artifact']['sha256'] = hashlib.sha256(raw).hexdigest()
    manifest['datasets'][0]['sample_index'].update(count=count, inline=deepcopy(document['samples'][:128]))
    seen = []
    for offset in range(0, count, 37):
        page = tools.invoke(root, 'get_solver_results', dict(query='samples', dataset_id='solid', offset=offset, limit=37))['page']
        seen += [row['sample'] for row in page['items']]
    assert seen == document['samples'] and len({s['id'] for s in seen}) == count
    assert seen[-1]['coordinates'] == {'time': .95}
    assert reads == ['asset-complete-index'] * ((count + 36) // 37)  # Once per call, never twice for overview + page.


def test_revision_change_diagnosed_and_old_full_snapshot_retained(complete_result_index):
    root, _, manifest, _, _ = complete_result_index
    old = tools.invoke(root, 'get_solver_results', {})
    old_bytes = Path(old['path']).read_bytes()
    manifest['revision'] = 'new-revision'
    with pytest.raises(ValueError, match='版本已变化'):
        tools.invoke(root, 'get_solver_results', dict(manifest_revision='real-index-revision', offset=40))
    assert Path(old['path']).read_bytes() == old_bytes


@pytest.mark.parametrize('args', [dict(offset=-1), dict(limit=201), dict(limit=True), dict(query='unknown')])
def test_invalid_result_paging_is_rejected(complete_result_index, args):
    root, *_ = complete_result_index
    with pytest.raises(ValueError):
        tools.invoke(root, 'get_solver_results', args)


def test_inspection_dispatch_uses_host_grants_without_creating_solver_workspace(tmp_path, monkeypatch):
    from PIL import Image
    external = tmp_path / 'attachment.png'
    Image.new('RGB', (2, 3), 'blue').save(external)
    root = tmp_path / 'conversation'
    root.mkdir()
    monkeypatch.setattr(tools, '_client', lambda *_: pytest.fail('Image inspection must not create a solver workspace'))
    result = tools.invoke(root, 'inspect_project_image', {'path': str(external)}, SimpleNamespace(workflow=lambda: {'allowedImports': [str(external)]}))
    assert result['width'] == 2 and result['source']['kind'] == 'authorized_attachment'


def test_authorized_manifest_attachment_is_frozen_without_granting_its_parent(tmp_path):
    root = tmp_path / 'conversation'
    root.mkdir()
    attachment = tmp_path / 'attachment.json'
    raw = b'{"job_id":"real","revision":"saved"}'
    attachment.write_bytes(raw)
    adapter = SimpleNamespace(workflow=lambda: dict(allowedImports=[str(attachment)]))
    args = tools._result_reference_args(root, dict(manifest_path=str(attachment)), adapter)
    assert Path(args['manifest_path']).is_relative_to(root)
    assert args['_attached_bytes'] == raw == attachment.read_bytes()
    assert not Path(args['manifest_path']).exists()  # No disk publication until the public job is verified.
    with pytest.raises(ValueError, match='授权附件'):
        tools._result_reference_args(root, dict(manifest_path=str(attachment.with_name('other.json'))), adapter)


def test_entity_set_phase_and_display_index_paging(complete_result_index):
    root, client, manifest, *_ = complete_result_index
    manifest['datasets'][0]['fields'] = [dict(id='water.pressure', unit='Pa', association=dict(spatial=True, entity_set='water'))]
    samples = [dict(id=str(i), coordinates={'time': i / 100}, artifact={'artifact_id': str(i), 'sha256': 'c'*64}) for i in range(1001)]
    options = dict(sources=[dict(id='vtu:water', phase='water', job_id=manifest['job_id'], server_manifest_revision=manifest['revision'], samples=samples)], issues=[])
    overview, page = tools._result_query(client, manifest, dict(query='display_sources', phase='water'), options)
    assert overview[0]['phases'] == ['water']
    assert 'samples' not in page['items'][0] and page['items'][0]['sample_count'] == 1001
    _, page = tools._result_query(client, manifest, dict(query='samples', source_id='vtu:water', offset=1000, limit=10), options)
    assert page['items'][0]['sample'] == samples[-1] and page['next_offset'] is None


def test_thousand_dataset_overview_is_also_explicitly_paged(complete_result_index):
    root, _, manifest, *_ = complete_result_index
    manifest['datasets'] = [dict(id='dataset-' + str(i), fields=[], sample_index={'count': 0, 'inline': []}) for i in range(1001)]
    result = tools.invoke(root, 'get_solver_results', dict(limit=7, offset=994))
    assert len(result['overview']) == len(result['page']['items']) == 7
    assert result['page']['matched_count'] == 1001 and result['page']['next_offset'] is None
    assert result['page']['overview_scope'] == dict(matched_datasets=1001, returned_datasets=7, all_datasets_included=False)
    assert result['overview'][-1]['dataset_id'] == 'dataset-1000'
