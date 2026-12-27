"""A frame/field setter retains the actually displayed immutable source."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from test_display_sources import PvdClient
from tianix_solver_mcp import integration_tools as tools, native_geometry, native_results

pytestmark = pytest.mark.usefixtures('public_cpu_reader')


@pytest.fixture
def selected(tmp_path, monkeypatch, public_cpu_reader):
    from vtkmodules.vtkIOXML import vtkXMLUnstructuredGridReader, vtkXMLUnstructuredGridWriter
    client = PvdClient(tmp_path)
    # Like saved NPZ derived scalars, pressure here exists only in the real NPZ
    # representation. Changing source may not relabel another VTU field as it.
    for i, original in enumerate(client.vtus):
        path = client.locations[original['artifact_id']]
        reader = vtkXMLUnstructuredGridReader(); reader.SetFileName(str(path)); reader.Update()
        grid = reader.GetOutput(); grid.GetPointData().RemoveArray('pressure')
        writer = vtkXMLUnstructuredGridWriter(); writer.SetFileName(str(path)); writer.SetInputData(grid)
        assert writer.Write()
        replacement = client.asset(path.read_bytes())
        client.locations[replacement['artifact_id']] = path
        client.vtus[i] = replacement
        client.manifest['artifacts'] = [dict(replacement, display_name=item['display_name'])
            if item['artifact_id'] == original['artifact_id'] else item for item in client.manifest['artifacts']]
    monkeypatch.setattr(tools, '_result_context', lambda *_: (client, {}, 'job-public', None))
    monkeypatch.setattr(native_geometry, 'engine_process_alive', lambda *_: True)
    monkeypatch.setattr(native_geometry, 'start_engine', lambda *_: dict(status='starting'))
    calls = []
    def show(root, args, reader, job, *_):
        calls.append(deepcopy(args))
        return native_results.show(root, dict(args, wait_seconds=0), reader, job)
    monkeypatch.setattr(tools, '_show_result', show)
    def activate(source_format='mpm.native.npz', field='water.pressure'):
        path, catalog, frame = native_results.prepare(tmp_path, dict(source_format=source_format,
            field_id=field, frame_index=0), client, 'job-public')
        base = native_geometry.provider_paths(tmp_path, 'native')
        native_geometry.atomic_json(base / 'engine.json', dict(status='ready', pid=12345, runtime_id='synthetic-owned-native',
            active_directory=str(tmp_path.resolve())))
        native_geometry.atomic_json(base / 'result-state.json', dict(available=True, enabled=True, error=None,
            pid=12345, runtime_id='synthetic-owned-native', directory=str(tmp_path.resolve()),
            job_id='job-public', manifest_revision=client.manifest['revision'], catalog_path=str(path),
            dataset_id=catalog['dataset']['id'], sample_id=catalog['selected_sample_id']))
        return path, catalog, frame
    return tmp_path, client, activate, calls


def actual(response):
    assert response['pending'] and not response['display_requested']
    catalog = json.loads(Path(response['catalog_path']).read_text(encoding='utf-8'))
    sample = next(item for item in catalog['samples'] if item['id'] == catalog['selected_sample_id'])
    if catalog.get('layers'):
        layer = next(item for item in catalog['layers'] if item['dataset_id'] == catalog['dataset']['id'])
        assert len(catalog['layers']) == 2
        catalog = layer['catalog']
        sample = catalog['samples'][sample['layer_indices'][layer['dataset_id']]]
    frame = json.loads(Path(sample['cache_path']).read_text(encoding='utf-8'))
    return catalog, frame


@pytest.mark.parametrize('field', ['water.pressure', 'water.mass'])
def test_common_setter_retains_explicit_npz_source_sample_and_full_saved_count(selected, field):
    root, client, activate, calls = selected
    _path, original, _frame = activate()
    manifest = deepcopy(client.manifest)
    response = tools.set_result_view(root, dict(field=field, frame='last'), {})
    catalog, frame = actual(response)
    assert calls[-1]['source_format'] == 'mpm.native.npz'
    assert catalog['dataset']['id'] == response['selection']['dataset_id'] == original['dataset']['id'] == 'water'
    assert response['selection']['source_format'] == 'mpm.native.npz'
    assert frame['sample_id'] == response['selection']['sample_id'] == client.samples[-1]['id']
    assert frame['coordinates'] == response['selection']['coordinates'] == client.samples[-1]['coordinates']
    assert catalog['job_id'] == 'job-public' and catalog['manifest_revision'] == client.manifest['revision']
    assert frame['source_artifact'] == client.samples[-1]['representations'][0]['artifact']
    assert frame['preview']['source_count'] == frame['preview']['display_count'] == 1
    assert catalog['selected_field_id'] == field and client.manifest == manifest
    assert all(reference['artifact_id'] not in client.downloads for reference in client.vtus)


def test_no_current_selection_still_defaults_to_complete_vtu_with_distinct_identity(selected):
    root, client, _activate, calls = selected
    response = tools.set_result_view(root, dict(field='water.mass', frame='last'), {})
    catalog, frame = actual(response)
    assert 'source_format' not in calls[-1]
    assert catalog['dataset']['id'] == response['selection']['dataset_id'] == 'vtu:water'
    assert response['selection']['source_format'] == 'mpm.native.vtu'
    assert frame['sample_id'] != client.samples[-1]['id']
    assert frame['source_artifact'] == client.vtus[-1]
    assert frame['preview']['source_count'] == frame['preview']['display_count'] == 3


def test_current_complete_vtu_is_retained_and_missing_field_never_falls_back_to_npz(selected):
    root, client, activate, calls = selected
    activate('mpm.native.vtu', 'water.mass')
    response = tools.set_result_view(root, dict(field='water.mass', frame='last'), {})
    catalog, frame = actual(response)
    assert calls[-1]['dataset_id'] == 'vtu:water' and calls[-1]['source_format'] == 'mpm.native.vtu'
    assert frame['preview']['display_count'] == 3 and catalog['dataset']['id'] == 'vtu:water'
    with pytest.raises(ValueError, match='当前样本中不存在'):
        tools.set_result_view(root, dict(field='water.pressure', frame='last'), {})
    # The same real field can be selected explicitly from its actual NPZ source.
    response = tools.set_result_view(root, dict(field='water.pressure', frame='last', source_format='mpm.native.npz'), {})
    catalog, frame = actual(response)
    assert frame['preview']['display_count'] == 1 and catalog['dataset']['id'] == 'water'


@pytest.mark.parametrize('explicit_format', ['auto', 'mpm.native.vtu'])
def test_explicit_new_source_overrides_prior_npz_without_relabelling_fields(selected, explicit_format):
    root, client, activate, calls = selected
    path, _catalog, _frame = activate()
    original = path.read_bytes()
    response = tools.set_result_view(root, dict(field='water.mass', frame='last', source_format=explicit_format), {})
    catalog, frame = actual(response)
    assert calls[-1]['source_format'] == explicit_format
    assert catalog['dataset']['id'] == 'vtu:water' and frame['preview']['display_count'] == 3
    with pytest.raises(ValueError, match='当前样本中不存在|同完整点数'):
        tools.set_result_view(root, dict(field='water.pressure', frame='last', source_format=explicit_format), {})
    assert path.read_bytes() == original


@pytest.mark.parametrize('change', ['job_id', 'manifest_revision'])
def test_selected_job_or_version_mismatch_never_falls_back_to_another_source(selected, monkeypatch, change):
    root, client, activate, _calls = selected
    activate()
    active = native_results.active(root)
    active[change] = 'different-job' if change == 'job_id' else 'f' * 64
    monkeypatch.setattr(native_results, 'active', lambda *_: active)
    with pytest.raises(ValueError):
        tools.set_result_view(root, dict(field='water.mass', frame='last'), {})
    assert _calls == []


def test_explicit_other_dataset_is_not_overridden_by_current_choice(selected):
    root, client, activate, calls = selected
    activate()
    other = deepcopy(client.manifest['datasets'][0]); other['id'] = 'other-published-set'
    client.manifest['datasets'].append(other)
    response = tools.set_result_view(root, dict(field='water.mass', frame='last', dataset_id=other['id']), {})
    catalog, frame = actual(response)
    assert calls[-1]['dataset_id'] == catalog['dataset']['id'] == other['id']
    assert 'source_format' not in calls[-1] and frame['preview']['display_count'] == 1


def test_current_source_coordinates_must_still_match_authoritative_sample(selected):
    root, client, activate, calls = selected
    _path, catalog, _frame = activate()
    source = Path(catalog['samples'][0]['full_source_request'])
    request = json.loads(source.read_text(encoding='utf-8'))
    request['sample']['coordinates']['time'] = .009
    source.write_text(json.dumps(request), encoding='utf-8')
    with pytest.raises(ValueError, match='公开数据集、样本或资产'):
        tools.set_result_view(root, dict(field='water.mass', frame='last'), {})
    assert not calls and client.manifest['datasets'][0]['sample_index']['inline'][0]['coordinates'] == {'time': 0.}
