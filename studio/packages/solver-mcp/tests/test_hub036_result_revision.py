"""One historical results request must never change to a newer publication."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_hub036_snapshot_timeline import Client, read
from test_result_sources import service
from tianix_solver_mcp import integration_tools as tools, native_results, precision_cad as cad

OLD, NEW = '1' * 64, '2' * 64


class Publications(Client):
    workspace_id = 'ws'

    def __init__(self):
        super().__init__()
        self.calls = []
        for step in (0, 3, 5):
            sample = self.add('water', str(step), dict(time=step / 10, step=step), step=step, time=step / 10)
            if step != 3:
                sample['field_ids'].append('pressure')
            sample['representations'][0].update(format_version='1.0.0', field_ids=sample['field_ids'])
            self.manifest['artifacts'][-1].update(display_name=str(step) + '.npz', role='native-output')
        self.manifest.update(workspace_id='ws', solver=dict(id='mpm.unified.implicit'))
        self.manifest['datasets'][0]['fields'] = [
            dict(id=field, association=dict(spatial=True, kind='particle', entity_set='water'))
            for field in ('mass', 'pressure')]
        self.latest = deepcopy(self.manifest)
        self.latest['revision'] = NEW
        index = self.latest['datasets'][0]['sample_index']
        del index['inline'][1]
        index['count'] -= 1
        del self.latest['artifacts'][1]

    def results(self, job_id, revision=None):
        assert job_id == 'job'
        self.calls.append(revision)
        return deepcopy(self.manifest if revision == OLD else self.latest)


@pytest.fixture
def owned(tmp_path, monkeypatch):
    tools._save(tmp_path, dict(workspace_id='ws', job_id='job', jobs={'job': dict(status='succeeded')}))
    client = Publications()
    monkeypatch.setattr(tools, '_client', lambda root: (client, tools._load(root)))
    monkeypatch.setattr(cad, 'available', lambda: True)
    monkeypatch.setattr(cad, 'independent', lambda: True)
    return tmp_path, client


def show(root, **options):
    return tools.invoke(root, 'show_solver_result', dict(
        dict(job_id='job', dataset_id='water', field_id='mass', frame_index=1, manifest_revision=OLD), **options))


def unchanged(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob('*') if p.is_file()}


def test_legacy_read_show_unpinned_follow_and_restart(owned):
    root, client = owned
    selected = show(root)
    assert selected['manifest_revision'] == OLD and client.calls == [OLD]
    assert selected['selected_sample_id'] == '3' and selected['dual_phase_series']['frame_count'] == 3
    snapshot = unchanged(root)
    with pytest.raises(ValueError, match='场'):
        show(root, field_id='pressure')
    assert snapshot == unchanged(root)
    out = tools.invoke(root, 'get_solver_results', dict(job_id='job', manifest_revision=OLD, full=True))
    assert out['manifest']['revision'] == OLD and read(out['path'])['revision'] == OLD
    latest = tools.invoke(root, 'open_solver_result', dict(job_id='job', field_id='mass', frame_index=1))
    assert latest['selected_sample_id'] == '5' and client.calls[-1] is None
    assert show(root)['dual_phase_series']['selected_frame_path'] == selected['dual_phase_series']['selected_frame_path']


@pytest.mark.parametrize('context', [dict(job_id='job', manifest_revision=OLD),
                                     dict(nativeResultView=dict(jobId='job', manifestRevision=OLD))])
def test_explicit_view_context_wins_over_saved_newer_selection(owned, context):
    root, client = owned
    show(root, manifest_revision=NEW)
    result = tools.set_result_view(root, dict(field='mass', frame=1), context)
    assert result['manifest_revision'] == OLD and result['selection']['sample_id'] == '3'
    assert client.calls[-1] == OLD


@pytest.mark.parametrize('action', ['get_solver_results', 'show_solver_result', 'download_solver_artifacts'])
@pytest.mark.parametrize('change', ['job_id', 'revision', 'workspace_id', 'client_workspace', 'empty_revision',
                                    'missing_job', 'missing_revision'])
def test_misbound_result_has_no_publication_or_workflow_side_effects(owned, action, change):
    root, client = owned
    if change == 'client_workspace':
        client.workspace_id = 'wrong'
    elif change in ('missing_job', 'missing_revision'):
        del client.manifest['job_id' if change == 'missing_job' else 'revision']
    elif change != 'empty_revision':
        client.manifest[change] = NEW if change == 'revision' else 'wrong'
    workflows = []
    adapter = SimpleNamespace(workflow=lambda *a, **kw: workflows.append(kw))
    original = unchanged(root)
    args = dict(job_id='job', manifest_revision='' if change == 'empty_revision' else OLD,
                field_id='mass', frame_index=1, artifact_ids=['3'])
    with pytest.raises(ValueError):
        tools.invoke(root, action, args, adapter)
    assert original == unchanged(root) and not workflows and not client.downloads


def test_nonindexed_reader_and_adapter_are_also_bound(owned, monkeypatch):
    root, client = owned
    monkeypatch.setattr(cad, 'independent', lambda: False)
    monkeypatch.setattr(cad, 'available', lambda: False)
    calls = []
    def read_display(root, args, reader, job):
        calls.append(reader.results(job)['revision'])
        return dict(ok=True)
    monkeypatch.setattr(native_results, 'show', read_display)
    adapter = SimpleNamespace(workflow=lambda *a, **kw: calls.append(kw.get('manifestRevision')))
    tools.invoke(root, 'show_solver_result', dict(job_id='job', manifest_revision=OLD), adapter)
    assert calls == [OLD, OLD] and client.calls == [OLD]
    client.manifest['workspace_id'] = 'elsewhere'
    with pytest.raises(ValueError):
        tools.invoke(root, 'show_solver_result', dict(job_id='job', manifest_revision=OLD), adapter)
    assert calls == [OLD, OLD]


def test_snapshot_view_cannot_rebind_during_a_request(owned):
    root, client = owned
    view = native_results.snapshot_view(client, 'job', dict(manifest_revision=OLD))
    assert view.results('job')['revision'] == OLD
    with pytest.raises(ValueError):
        native_results.snapshot_view(view, 'job', dict(manifest_revision=NEW))
    assert client.calls == [OLD]


def test_workflow_revision_survives_owned_desktop_route(owned, monkeypatch):
    from tianix_solver_mcp import studio_result_tools
    root, client = owned
    monkeypatch.setattr(studio_result_tools.shared, '_project_root', lambda: root)
    calls = []
    state = dict(nativeResultView=dict(jobId='job', manifestRevision=OLD))
    adapter = SimpleNamespace(workflow=lambda route, **kw: state if route == '/read' else calls.append(kw))
    result = studio_result_tools.ResultTools.set_result_view(
        adapter, dict(field='mass', frame=1), state)
    assert result['manifest_revision'] == OLD and client.calls == [OLD]
    assert calls == [dict(jobId='job', manifestRevision=OLD, fieldSelection=dict(
        framePath=result['dual_phase_series']['selected_frame_path'],
        fields=[dict(datasetId='water', phase='water', sampleId='3', fieldId='mass', component='magnitude')]))]


def test_failed_import_does_not_replace_local_run_record(tmp_path):
    import json
    import numpy as np
    from tianix_solver_mcp import unified_results
    run = tmp_path / 'local'
    (run / 'output').mkdir(parents=True)
    np.savez(run / 'output/water_state.npz', coordinates=np.ones((2, 3)), mass=np.ones(2), time_s=0., step=0)
    path = run / 'result.json'
    path.write_text(json.dumps(dict(schema_version=1, solver='coupled', state='completed',
                                    files=dict(other=['output/water_state.npz']))))
    client = unified_results.open_run(tmp_path, path)
    saved = unchanged(tmp_path)
    with pytest.raises(ValueError):
        tools.invoke(tmp_path, 'open_solver_result', dict(run_result_path=str(path), manifest_revision=OLD))
    assert unchanged(tmp_path) == saved
    assert unified_results.reopen(tmp_path, client.source['job_id'], client.manifest['revision']).source == client.source


def test_wrong_external_workspace_is_not_frozen_or_selected(tmp_path, service):
    import json
    root = tmp_path / 'project'
    root.mkdir()
    attachment = tmp_path / 'authorized.json'
    doc = dict(service['manifest'], workspace_id='wrong')
    attachment.write_text(json.dumps(doc))
    adapter = SimpleNamespace(workflow=lambda: dict(allowedImports=[str(attachment)]))
    args = dict(job_id='job-old', manifest_revision=doc['revision'], manifest_path=str(attachment))
    with pytest.raises(ValueError):
        tools.invoke(root, 'get_solver_results', args, adapter)
    assert not unchanged(root)
    attachment.write_text(json.dumps(service['manifest']))
    result = tools.invoke(root, 'get_solver_results', args, adapter)
    frozen = Path(result['result_source']['attachment']['path'])
    assert frozen.is_relative_to(root) and frozen.read_bytes() == attachment.read_bytes()


def test_downloading_archived_sample_is_bound_to_its_receipt(owned):
    root, client = owned
    out = tools.invoke(root, 'download_solver_artifacts', dict(job_id='job', manifest_revision=OLD, artifact_ids=['3']))
    assert out['manifest_revision'] == OLD and client.calls == [OLD]
    assert Path(out['files'][0]['path']).read_bytes() == client.assets['3']
