"""Physical sample identity across restarts, sparse phases and legacy pauses."""
from hashlib import sha256
import io
import json
from pathlib import Path

import numpy as np
import pytest

from particraft_cad import result_preview as reader
from particraft_cad.errors import CadError
from tianix_solver_mcp import integration_tools, precision_cad as cad


class Client:
    def __init__(self):
        self.assets = {}
        self.downloads = []
        self.manifest = dict(job_id='job', revision='1' * 64, datasets=[], artifacts=[], complete=True)

    def add(self, phase, name, coords, *, step=None, time=None, display=None, grid_pressure=False):
        stream = io.BytesIO()
        columns = dict(coordinates=np.zeros((3, 3)), velocity=np.ones((3, 3)), mass=np.ones(3))
        if step is not None:
            columns['step'] = step
        if time is not None:
            columns['time_s'] = time
        if grid_pressure:
            columns.update(pressure=np.arange(3.), pressure_valid=np.ones(3))
        np.savez(stream, **columns)
        data = self.assets[name] = stream.getvalue()
        ref = dict(artifact_id=name, sha256=sha256(data).hexdigest())
        self.manifest['artifacts'].append(dict(ref, display_name=display or ('output/' + phase + '_state.npz')))
        sample = dict(id=name, coordinates=coords, field_ids=['velocity', 'position', 'mass'],
                      representations=[dict(artifact=ref, format_id='mpm.unified.snapshot.npz')])
        ds = next((d for d in self.manifest['datasets'] if d['id'] == phase), None)
        if ds is None:
            ds = dict(id=phase, sample_index=dict(count=0, inline=[]))
            self.manifest['datasets'].append(ds)
        ds['sample_index']['inline'].append(sample)
        ds['sample_index']['count'] += 1
        return sample

    def results(self, job_id, revision=None):
        return self.manifest

    def download_artifact(self, aid, dest, digest):
        self.downloads.append(aid)
        dest.write_bytes(self.assets[aid])

    def build(self, root, **options):
        return cad.materialize_unified_dual_phase_series(root, self, 'job', self.manifest, **options)


def read(path):
    return json.loads(Path(path).read_bytes())


@pytest.mark.parametrize('complete', [False, True])
def test_real_pause_between_scheduled_frames_and_unplanned_final(tmp_path, complete, monkeypatch):
    c = Client()
    c.manifest['complete'] = complete
    for step in (0, 12):
        c.add('rigid_surface', 'rigid-' + str(step), dict(time=step / 10, step=step))
        c.add('water', 'water-' + str(step), dict(time=step / 10),
              display=f'output/snapshots/step-{step:06d}/water_state.npz')
    # Neither sample position nor the list position in another phase is a step.
    c.add('water', 'pause', dict(time=.7), step=7, time=.7, grid_pressure=True)
    c.add('solid', 'end', dict(time_s=1.3), time=1.3, step=13)
    monkeypatch.setattr(integration_tools, '_result_context', lambda *_: (c, {}, 'job', None))
    opts = dict(target_job_id='job', target_manifest_revision=c.manifest['revision'])
    info = cad.ensure_workspace_job_results(tmp_path, **opts)
    index = read(info['series_path'])
    assert [r['step'] for r in index['frames']] == [0, 7, 12, 13]
    assert 'rigid-12' not in c.downloads and not cad.ensure_workspace_job_results(tmp_path, **opts)['materialized']
    path = index['frames'][1]['path']
    cad.ensure_workspace_job_results(tmp_path, **opts, target_frame_path=path)
    frame, _ = reader.load_result_frame_binary(tmp_path, path)
    assert frame['step'] == 7 and frame['time'] == .7 and set(frame['phases']) == {'water'}
    water = frame['phases']['water']
    assert set(water['ranges']) == {'velocity_magnitude', 'velocity_x', 'velocity_y', 'velocity_z'}
    selected_mass, _ = reader.load_result_frame_binary(tmp_path, path, phase_fields={'water': 'mass'})
    assert set(selected_mass['phases']['water']['ranges']) == {'mass'}
    geometry, _ = reader.load_result_frame_binary(tmp_path, path, phase_fields={'water': 'position'})
    assert geometry['phases']['water']['total_points'] == 3 and not geometry['phases']['water']['ranges']
    with pytest.raises(CadError):
        reader.load_result_frame_binary(tmp_path, path, phase_fields={'water': 'pressure'})
    selected = c.build(tmp_path, selection=dict(dataset_id='water', selected_sample_id='pause',
                                               selected_coordinates=dict(time=.7), field_id='velocity'))
    assert selected['selected_frame_path'] == path
    exported = c.build(tmp_path, all_frames=True)
    assert exported['ready_frame_count'] == 4 and read(exported['series_path'])['frames'] == index['frames']
    assert read(exported['series_path'])['selected_frame_path'] == path
    assert set(read(tmp_path / index['frames'][3]['path'])['phases']) == {'solid'}
    assert c.downloads.count('pause') == 1


def test_field_registration_is_explicit_and_bound_to_each_phase_sample(tmp_path):
    from tianix_solver_mcp import native_results
    from types import SimpleNamespace

    c = Client()
    c.manifest['solver'] = dict(id='mpm.unified.implicit')
    for phase, steps in [('water', [0, 4, 5]), ('solid', [0, 5]), ('rigid_surface', [5])]:
        field = 'contact_normal_traction_pa' if phase == 'rigid_surface' else 'velocity'
        for step in steps:
            sample = c.add(phase, phase + str(step), dict(time=step / 10, step=step))
            sample['field_ids'] = [field]
            sample['representations'][0].update(format_version='1.0.0', field_ids=[field])
        c.manifest['datasets'][-1]['fields'] = [dict(id=field, association=dict(spatial=True))]
    writes = []
    adapter = SimpleNamespace(workflow=lambda route, **body: writes.append(body))

    def show(**options):
        client = native_results.SnapshotView(c, 'job', c.manifest)
        return integration_tools._show_result(tmp_path, options, client, 'job', dict(kind='submitted'), adapter)

    rigid = dict(datasetId='rigid_surface', phase='rigid', sampleId='rigid_surface5',
                 fieldId='contact_normal_traction_pa', component='magnitude')
    first = show(dataset_id='rigid_surface', field_id=rigid['fieldId'], frame_index=0)
    path = first['dual_phase_series']['selected_frame_path']
    assert path.endswith('000002.json')
    assert writes[0]['fieldSelection'] == dict(framePath=path, fields=[rigid])
    patch = dict(dataset_id='rigid_surface', field_id=rigid['fieldId'])
    show(dataset_id='water', field_id='velocity', component=0, frame_index=2,
         layers=[patch, dict(dataset_id='solid', visible=True)])
    assert writes[1]['fieldSelection'] == dict(framePath=path, fields=[
        dict(datasetId='water', phase='water', sampleId='water5', fieldId='velocity', component=0), rigid])
    show(dataset_id='solid', field_id='velocity', component=2, frame_index=1)
    assert writes[2]['fieldSelection']['fields'] == [
        dict(datasetId='solid', phase='solid', sampleId='solid5', fieldId='velocity', component=2)]
    show(dataset_id='water', frame_index=2, layers=[dict(patch, coloring='solid')])
    assert 'fieldSelection' not in writes[-1]
    series = Path(first['dual_phase_series']['series_path'])
    before = series.read_bytes()
    with pytest.raises(ValueError):
        show(dataset_id='water', frame_index=1, layers=[patch])
    c.manifest['datasets'][-1]['sample_index']['inline'][0]['representations'][0]['field_ids'] = []
    with pytest.raises(ValueError):
        show(dataset_id='water', frame_index=2, layers=[patch])
    assert len(writes) == 4 and series.read_bytes() == before


def test_same_time_unique_anchor_and_ordinal_collision(tmp_path):
    c = Client()
    c.add('water', 'w', dict(time=.5))
    c.add('solid', 's0', dict(time=0., step=0))
    c.add('solid', 's5', dict(time=.5, step=5))
    rows = read(c.build(tmp_path)['series_path'])['frames']
    assert len(rows) == 2 and set(read(tmp_path / rows[0]['path'])['phases']) == {'solid'}
    assert set(read(tmp_path / rows[1]['path'])['phases']) == {'water', 'solid'}
    assert c.downloads == ['s0']


@pytest.mark.parametrize('defect', ['step_collision', 'time_reversal', 'same_phase', 'nan', 'bool', 'bad_path',
                                    'no_clock', 'corrupt', 'snapshot_time', 'snapshot_step', 'missing_rep'])
def test_no_guessing_on_inconsistent_or_unverifiable_metadata(tmp_path, defect):
    c = Client()
    c.add('solid', 's', dict(step=5, time=.5))
    if defect == 'step_collision':
        c.add('water', 'w', dict(step=5, time=.6))
    elif defect == 'time_reversal':
        c.add('water', 'w', dict(step=1, time=.7))
    elif defect == 'same_phase':
        c.add('solid', 's2', dict(time=.5))
    elif defect in ('nan', 'bool'):
        c.add('water', 'w', dict(step=6, time=float('nan') if defect == 'nan' else True))
    elif defect == 'bad_path':
        c.add('water', 'w', dict(step=6, time=.6), display='output/snapshots/step-7/water_state.npz')
    elif defect == 'no_clock':
        c.add('water', 'w', {})
    elif defect == 'corrupt':
        c.add('water', 'w', dict(time=.7), step=7)
        c.assets['w'] += b'changed'
    elif defect == 'snapshot_time':
        c.add('water', 'w', dict(time=.7), time=.6, step=7)
    elif defect == 'snapshot_step':
        c.add('water', 'w', dict(time=.5), time=.5, step=7)
    else:
        c.add('water', 'w', dict(time=.5))['representations'] = []
    with pytest.raises(ValueError):
        c.build(tmp_path, all_frames=True)
    assert not list(tmp_path.glob('results/*/series.json'))


@pytest.mark.parametrize('selection', [
    dict(selected_sample_id='wrong', selected_coordinates=dict(time=.5, step=5)),
    dict(selected_sample_id='w', selected_coordinates=dict(time=.6, step=6)),
    dict(selected_sample_id='w', field_id='pressure'),
])
def test_selection_does_not_substitute_a_field_or_time(tmp_path, selection):
    c = Client()
    c.add('water', 'w', dict(time=.5, step=5))
    with pytest.raises(ValueError):
        c.build(tmp_path, selection=dict(dataset_id='water', **selection))


def test_old_index_is_rebuilt_and_direct_reads_require_the_new_binding(tmp_path, monkeypatch):
    c = Client()
    c.add('water', 'w', dict(step=3, time=.2))
    monkeypatch.setattr(integration_tools, '_result_context', lambda *_: (c, {}, 'job', None))
    info = cad.ensure_workspace_job_results(tmp_path, target_job_id='job')
    path = Path(info['series_path'])
    index = read(path)
    relative = index['frames'][0]['path']
    index.pop('snapshot_index_version', None)
    path.write_text(json.dumps(index))
    with pytest.raises(CadError):
        reader.load_result_frame_binary(tmp_path, relative)
    refreshed = cad.ensure_workspace_job_results(tmp_path, target_job_id='job')
    assert refreshed['materialized'] and read(refreshed['series_path'])['snapshot_index_version']
    with pytest.raises(CadError):
        reader.load_result_octree_grid_binary(tmp_path, info['series_dir'], step=0)


@pytest.mark.parametrize('coords_step', [False, True])
def test_indexed_layer_selection_returns_actual_sample_and_never_borrows_other_phase(tmp_path, coords_step, monkeypatch):
    from tianix_solver_mcp import native_results
    c = Client()
    c.manifest['solver'] = dict(id='mpm.unified.implicit')
    for phase, steps in [('water', [0, 7, 9]), ('solid', [0, 9])]:
        for step in steps:
            coords = dict(time=step / 10)
            if coords_step:
                coords['step'] = step
            sample = c.add(phase, phase + str(step), coords, step=step, time=coords['time'])
            sample['representations'][0].update(format_version='1.0.0', field_ids=sample['field_ids'])
        c.manifest['datasets'][-1]['fields'] = [dict(id='velocity', shape=[3], components=['x', 'y', 'z'],
                                                    association=dict(kind='particle', entity_set=phase, spatial=True))]
    client = native_results.SnapshotView(c, 'job', c.manifest)
    for phase, step, pos in [('water', 7, 1), ('solid', 9, 2)]:
        result = native_results.show(tmp_path, dict(dataset_id=phase, frame_index=1, field_id='velocity'), client, 'job')
        assert result['selected_sample_id'] == phase + str(step)
        catalog = read(result['catalog_path'])
        assert catalog['samples'][1]['layer_indices'] == {'water': 1, 'solid': None}
        index = c.build(tmp_path, selection=result)
        assert index['selected_frame_path'] == read(index['series_path'])['frames'][pos]['path']
        restored = integration_tools._current_display_source(tmp_path, client, c.manifest, dict(
            job_id='job', manifest_revision=c.manifest['revision'], dataset_id=phase, field_id='velocity',
            catalog_path=result['catalog_path'], sample_id=catalog['selected_sample_id']))
        assert restored['dataset_id'] == phase
        catalog['samples'][pos]['layer_indices'][phase] = 0
        with pytest.raises(ValueError):
            native_results.indexed_sample(catalog, catalog['selected_sample_id'])

    monkeypatch.setattr(integration_tools, '_result_context', lambda *_: (c, {}, 'job', None))
    monkeypatch.setattr(cad, 'independent', lambda: True)
    monkeypatch.setattr(cad, 'available', lambda: True)
    context = dict(job_id='job', manifest_revision=c.manifest['revision'])
    for phase, pos in [('water', 1), ('solid', 2)]:
        result = integration_tools.set_result_view(
            tmp_path, dict(dataset_id=phase, frame=1, field='velocity'), context)
        series = result['dual_phase_series']
        assert result['selection']['frame_index'] == 1
        assert series['selected_frame_path'] == read(series['series_path'])['frames'][pos]['path']

    with pytest.raises(ValueError):
        integration_tools.set_result_view(tmp_path, dict(dataset_id='water', frame=1, field='pressure'), context)
    with pytest.raises(ValueError):
        native_results.show(tmp_path, dict(dataset_id='solid', restore_coordinates=dict(time=.7)), client, 'job')


def test_embedded_anchor_backfills_sparse_phase_in_either_order(tmp_path):
    c = Client()
    c.add('solid', 's', dict(time=.5), time=.5)
    c.add('water', 'w', dict(time=.5), step=31, time=.5)
    result = c.build(tmp_path)
    rows = read(result['series_path'])['frames']
    assert len(rows) == 1 and rows[0]['step'] == 31
    assert set(read(tmp_path / rows[0]['path'])['phases']) == {'water', 'solid'}


def test_topology_selection_requires_same_time_and_real_artifact(tmp_path):
    c = Client()
    c.add('solid', 's', dict(step=19, time=.1))
    sample = c.add('water', 'w', dict(time=.2), step=32, time=.2)
    topology = dict(sample, id='grid', field_ids=['leaf_level'])
    c.manifest['datasets'].append(dict(id='octree_topology', sample_index=dict(count=1, inline=[topology])))
    selection = dict(dataset_id='octree_topology', selected_sample_id='grid', field_id='leaf_level',
                     selected_coordinates=dict(time=.2))
    result = c.build(tmp_path, selection=selection)
    assert result['selected_frame_path'] == read(result['series_path'])['frames'][1]['path']
    topology['coordinates'] = selection['selected_coordinates'] = dict(time=.1)
    with pytest.raises(ValueError):
        c.build(tmp_path, selection=selection)


def test_real_step_without_time_reads_the_saved_clock(tmp_path):
    c = Client()
    c.add('water', 'w', dict(step=8), step=8, time=.125)
    row = read(c.build(tmp_path)['series_path'])['frames'][0]
    assert row['time'] == .125 and row['step'] == 8
