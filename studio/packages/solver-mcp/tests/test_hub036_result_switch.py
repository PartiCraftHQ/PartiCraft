"""Explicit Studio selection overrides an owned display default, never a binding."""
from copy import deepcopy
from pathlib import Path

import pytest

from test_hub036_result_revision import NEW, OLD, owned, unchanged
from test_native_results import PublicClient
from tianix_solver_mcp import integration_tools as tools, native_results as native, result_sources, studio_mcp


@pytest.fixture
def desktop(owned, monkeypatch):
    root, client = owned
    adapter = studio_mcp.StudioAdapter.__new__(studio_mcp.StudioAdapter)
    adapter.metadata = {}
    state = dict(solver={'adapter': 'mpm'}, intentRevision=1,
                 nativeResultView=dict(jobId='job', manifestRevision=NEW, revision=2))
    publications = []

    def workflow(route='/read', **body):
        if route == '/show-native-result':
            publications.append(body)
            state['nativeResultView'] = dict(body, revision=state['nativeResultView']['revision'] + 1)
        else:
            assert route == '/read'
        return deepcopy(state)

    monkeypatch.setattr(studio_mcp.shared, '_project_root', lambda: root)
    adapter.workflow = workflow
    return root, client, adapter, state, publications


def change(adapter, rev, field='mass'):
    args = dict(dataset_id='water', field=field, frame=1)
    if rev is not None:
        args['manifest_revision'] = rev
    return adapter.invoke('set_result_view', args)


def test_real_dispatch_both_directions_and_reopen(desktop):
    root, client, adapter, state, writes = desktop
    for choice, expected, sample in [(NEW, NEW, '5'), (OLD, OLD, '3'), (None, OLD, '3'), (NEW, NEW, '5')]:
        result = change(adapter, choice)
        assert result['manifest_revision'] == expected and result['selection']['sample_id'] == sample
        assert writes[-1] == dict(jobId='job', manifestRevision=expected, fieldSelection=dict(
            framePath=result['dual_phase_series']['selected_frame_path'],
            fields=[dict(datasetId='water', phase='water', sampleId=sample, fieldId='mass', component='magnitude')]))
        assert result['status'] == 'registered' and not result['applied'] and not result['pending']
        assert client.calls[-1] == expected
    change(adapter, OLD)
    latest = adapter.invoke('show_solver_result', dict(job_id='job', dataset_id='water', field_id='mass', frame_index=1))
    assert latest['manifest_revision'] == NEW and client.calls[-1] is None


def test_same_frame_field_switch_and_no_implicit_restore(desktop):
    root, client, adapter, state, writes = desktop
    first = change(adapter, NEW)
    original = deepcopy(writes[0])
    second = change(adapter, NEW, 'pressure')
    assert first['dual_phase_series']['selected_frame_path'] == second['dual_phase_series']['selected_frame_path']
    assert writes[0] == original and original['fieldSelection']['fields'][0]['fieldId'] == 'mass'
    assert writes[1]['fieldSelection']['fields'] == [
        dict(datasetId='water', phase='water', sampleId='5', fieldId='pressure', component='magnitude')]
    assert native.native_geometry.read_json(Path(first['catalog_path']))['selected_field_id'] == 'mass'
    adapter.invoke('show_solver_result', dict(job_id='job'))
    assert writes[2] == dict(jobId='job', manifestRevision=NEW)


@pytest.mark.parametrize('component', [True, -1, 1, 'x'])
def test_invalid_scalar_component_cannot_replace_registered_field(desktop, component):
    root, client, adapter, state, writes = desktop
    previous = change(adapter, NEW)
    active = Path(previous['catalog_path'])
    before = active.read_bytes()
    with pytest.raises(ValueError, match='分量'):
        adapter.invoke('show_solver_result', dict(job_id='job', dataset_id='water', field_id='pressure',
                                                  component=component, frame_index=1, manifest_revision=NEW))
    assert len(writes) == 1 and active.read_bytes() == before


@pytest.mark.parametrize('defect', ['pressure', 'revision', 'readOnly', 'pending', 'workspace', 'reference', 'job'])
def test_rejected_change_keeps_previous_selection(desktop, monkeypatch, defect):
    root, client, adapter, state, writes = desktop
    change(adapter, NEW)
    if defect == 'pending':
        monkeypatch.setattr(native, 'view_state', lambda *_: dict(pending=True, requested_job_id='job',
                                                                  requested_manifest_revision=NEW))
    elif defect == 'readOnly':
        state['nativeResultView']['readOnly'] = True
    elif defect == 'reference':
        monkeypatch.setattr(result_sources, 'selected', lambda *_: 'job')
    elif defect == 'workspace':
        state['nativeResultView']['workspaceId'] = 'foreign'
    elif defect == 'job':
        state['nativeResultView']['jobId'] = 'different'
    before = unchanged(root)
    with pytest.raises(ValueError):
        change(adapter, '9' * 64 if defect == 'revision' else OLD, 'pressure' if defect == 'pressure' else 'mass')
    assert len(writes) == 1 and unchanged(root) == before


def test_direct_fixed_binding_and_remembered_job_do_not_conflict_silently(owned):
    root, client = owned
    args = dict(field='mass', frame=1, manifest_revision=OLD)
    for context in (dict(job_id='job', manifest_revision=NEW),
                    dict(job_id='other', nativeResultView=dict(jobId='job', manifestRevision=NEW)),
                    dict(job_id='job', nativeResultView=dict(jobId='job', manifestRevision=NEW, readOnly=True))):
        with pytest.raises(ValueError):
            tools.set_result_view(root, args, context)
    assert not client.calls
    result = tools.set_result_view(root, args, dict(nativeResultView=dict(jobId='job', manifestRevision=NEW)))
    assert result['manifest_revision'] == OLD and result['selection']['sample_id'] == '3'


@pytest.mark.parametrize('late', ['project', 'view', 'workspace', 'pending'])
@pytest.mark.parametrize('action', ['set_result_view', 'show_solver_result', 'remembered', 'latest'])
def test_response_after_navigation_is_not_published(desktop, monkeypatch, late, action):
    root, client, adapter, state, writes = desktop
    change(adapter, NEW)
    original = client.results
    def stale(*a, **kw):
        result = original(*a, **kw)
        if late == 'project':
            monkeypatch.setattr(studio_mcp.shared, '_project_root', lambda: root.parent / 'elsewhere')
        elif late == 'workspace':
            tools._save(root, dict(tools._load(root), workspace_id='foreign'))
        elif late == 'pending':
            monkeypatch.setattr(native, 'view_state', lambda *_: dict(pending=True))
        else:
            state['nativeResultView']['revision'] += 1
        return result
    client.results = stale
    before = unchanged(root)
    with pytest.raises(ValueError):
        if action == 'set_result_view':
            change(adapter, OLD)
        elif action == 'remembered':
            change(adapter, None)
        elif action == 'latest':
            adapter.invoke('show_solver_result', dict(job_id='job', field_id='mass', frame_index=1))
        else:
            adapter.invoke(action, dict(job_id='job', field_id='mass', frame_index=1, manifest_revision=OLD))
    assert len(writes) == 1
    assert all((root / path).read_bytes() == data for path, data in before.items() if path.name != 'state.json')


@pytest.mark.parametrize('wrong', ['missing', 'version', 'sample', 'dataset', 'job'])
def test_sample_preview_receipt_checked_before_asset_download(tmp_path, wrong):
    client = PublicClient(1)
    original = client.preview
    def corrupt(job_id, payload):
        reply = dict(original(job_id, payload), manifest_revision=client.manifest['revision'])
        if wrong == 'missing':
            del reply['manifest_revision']
        else:
            reply[dict(version='manifest_revision', sample='sample_id', dataset='dataset_id', job='job_id')[wrong]] = OLD
        return reply
    client.preview = corrupt
    with pytest.raises(ValueError):
        native.prepare(tmp_path, dict(display_budget=7, manifest_revision=client.manifest['revision']), client, 'job-public')
    assert not client.downloads and not list(tmp_path.rglob('catalog.json'))


def test_sampled_frames_prefetch_and_cache_require_same_revision(tmp_path, monkeypatch):
    monkeypatch.setattr(native._PREFETCH, 'submit', lambda *a: None)
    client = PublicClient(2)
    revision = client.manifest['revision']
    path, catalog, first = native.prepare(tmp_path, dict(display_budget=7, frame_index=0), client, 'job-public')
    native._prefetch(client, 'job-public', client.dataset, [client.samples[1]], path.parent,
                     catalog['display_budget'], 8388608, revision=revision)
    assert len(client.previews) == 2
    assert all(p['preferences'] == dict(manifest_revision=revision) for p in client.previews)
    cache = Path(catalog['samples'][0]['cache_path'])
    first['preview'].pop('manifest_revision')
    native.native_geometry.atomic_json(cache, first)
    for _ in range(2):
        _, _, restored = native.prepare(tmp_path, dict(display_budget=7, frame_index=0), client, 'job-public')
        assert restored['preview']['manifest_revision'] == revision
    assert len(client.previews) == 3


@pytest.mark.parametrize('defect', [None, 'wrong_version', 'wrong_sample', 'field', 'partial'])
def test_compact_json_uses_authenticated_envelope(tmp_path, defect):
    import json
    client = PublicClient(1)
    original = client.preview
    def compact(job, payload):
        receipt = original(job, payload)
        rep = receipt['representation']
        raw = json.loads(client.assets[rep['artifact']['artifact_id']])
        body = {key: raw[key] for key in ('positions', 'fields', 'entity_ids')}
        rep.update(semantics='point-cloud-preview', field_ids=list(payload['field_ids']))
        if defect == 'wrong_version':
            body['manifest_revision'] = OLD
        if defect == 'wrong_sample':
            body.update(format='mpm.point-cloud.json', version='1.0.0', dataset_id='water', sample_id='other')
        if defect == 'field':
            rep['field_ids'] = ['water.position']
        if defect == 'partial':
            body['dataset_id'] = 'water'
        rep['artifact'] = client.asset(json.dumps(body).encode())
        return receipt

    client.preview = compact
    if defect is None:
        frame = native._frame(client, 'job-public', client.dataset, client.samples[0], tmp_path, 7)
        assert frame['preview']['manifest_revision'] == client.manifest['revision']
        assert Path(frame['decoded_point_cloud_path']).is_file()
    else:
        with pytest.raises(ValueError):
            native._frame(client, 'job-public', client.dataset, client.samples[0], tmp_path, 7)
        assert not list((tmp_path / 'frames').glob('*.json'))


def test_late_frame_download_cannot_reselect_a_superseded_view(desktop, monkeypatch):
    root, client, adapter, state, writes = desktop
    change(adapter, NEW)
    pointer = native.native_geometry.provider_paths(root, 'native') / 'result-view.json'
    before = {p: p.read_bytes() for p in [pointer, *root.glob('results/imported-*/series.json')]}
    original = client.download_artifact

    def delayed(*args, **kwargs):
        original(*args, **kwargs)
        state['nativeResultView']['revision'] += 1

    monkeypatch.setattr(client, 'download_artifact', delayed)
    with pytest.raises(ValueError, match='迟到'):
        change(adapter, OLD)
    assert len(writes) == 1
    assert all(p.read_bytes() == raw for p, raw in before.items())
    assert set(root.glob('results/imported-*/series.json')) == set(before) - {pointer}


def test_failed_nonindexed_display_does_not_mark_revision_active(desktop, monkeypatch):
    from tianix_solver_mcp import precision_cad

    root, client, adapter, state, writes = desktop
    change(adapter, NEW)
    monkeypatch.setattr(precision_cad, 'independent', lambda: False)
    monkeypatch.setattr(precision_cad, 'available', lambda: False)
    before = unchanged(root)
    with pytest.raises(ValueError, match='场'):
        adapter.invoke('show_solver_result', dict(job_id='job', dataset_id='water', field_id='pressure',
                                                  frame_index=1, manifest_revision=OLD))
    assert len(writes) == 1 and before == unchanged(root)


def test_switch_respects_foreign_saved_job_and_ongoing_export(desktop, monkeypatch):
    root, client, adapter, state, writes = desktop
    for live in (dict(available=True, job_id='other', manifest_revision=NEW, catalog_path='other'),
                 dict(export=dict(busy=True))):
        monkeypatch.setattr(native, 'view_state', lambda *_: live)
        with pytest.raises(ValueError):
            change(adapter, OLD)
    assert not client.calls and not writes


@pytest.mark.parametrize('fault', [None, 'lossy', 'digest', 'role', 'format', 'ambiguous', 'clock', 'missing'])
def test_legacy_contact_requires_verified_untyped_snapshot(tmp_path, fault):
    from test_hub036_snapshot_timeline import Client
    from tianix_solver_mcp import precision_cad as cad

    client = Client()
    sample = client.add('rigid_surface', 'r', dict(time=.5), step=None if fault == 'missing' else 5,
                        time=.6 if fault == 'clock' else .5)
    meta = client.manifest['artifacts'][0]
    meta['role'] = 'static-topology' if fault == 'role' else 'native-output'
    rep = sample['representations'][0]
    del rep['format_id']
    rep['lossy'] = fault == 'lossy'
    if fault == 'digest':
        del meta['sha256']
    if fault == 'format':
        rep['format_id'] = 'mpm.native.vtu'
    if fault == 'ambiguous':
        sample['representations'].append(dict(rep))
    with pytest.raises(ValueError):
        cad._snapshot_frames(client, client.manifest, tmp_path)
    if fault:
        with pytest.raises(ValueError):
            cad._snapshot_frames(client, client.manifest, tmp_path, legacy_contact=True)
    else:
        frames, _ = cad._snapshot_frames(client, client.manifest, tmp_path, legacy_contact=True)
        assert list(frames) == [5]
