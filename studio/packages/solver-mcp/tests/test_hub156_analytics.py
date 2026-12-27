"""Exercise raw quantitative queries, contact scope and the development viewport fallback."""
import csv
import json
from pathlib import Path

import numpy as np
import pytest

from tianix_solver_mcp import integration_tools as tools, native_results, precision_cad
from test_hub036_snapshot_timeline import Client
from test_hub146_result_analytics import _query, _write_run


def test_quantiles_use_every_active_finite_value_and_export_csv(tmp_path):
    raw = np.arange(100_003, dtype=np.float64) + .000000012345
    raw[13] = np.nan
    active = np.ones(len(raw), dtype=np.uint8)
    active[::7] = 0
    _write_run(tmp_path, [(raw, active)])
    q = [0.95, 0.99, 0.999, 0.29, 0, 1]
    result = _query(tmp_path, 'stats', quantiles=q, save_csv_path='percentiles.csv')
    expected = np.quantile(raw[np.isfinite(raw) & (active > 0)], q)
    with (tmp_path / result['csv_path']).open(encoding='utf-8-sig', newline='') as stream:
        row = next(csv.DictReader(stream))
    assert result['requested_quantiles'] == q
    for label, value in zip(('p95', 'p99', 'p99.9', 'p29', 'p00', 'p100'), expected, strict=True):
        assert result['quantiles'][label] == value
        assert float(row[label]) == value


@pytest.mark.parametrize('bad', [[], None, 0.9, [True], [1.01], [-.01], [float('nan')]])
def test_invalid_percentiles(tmp_path, bad):
    _write_run(tmp_path, [(np.array([0.]), [1])])
    with pytest.raises(ValueError, match='quantiles'):
        _query(tmp_path, 'stats', quantiles=bad)


@pytest.mark.parametrize('query', ['probe', 'time_series'])
def test_no_wet_samples_are_distinct_from_zero_pressure(tmp_path, query):
    _write_run(tmp_path, [(np.array([0., 99., np.nan]), [1, 0, 1])])
    for point in ([1, 0, 0], [2, 0, 0], [200, 0, 0]):
        dry = _query(tmp_path, query, point_m=point, radius_m=.25)
        assert dry['ok'] and not dry['has_valid_samples']
        assert dry['valid_sample_count'] == 0 and dry['status'] == 'no_samples_at_probe'
        if query == 'probe':
            probe = dry['spatial_probe']
            assert probe['valid_sample_count'] == 0 and probe['status'] == 'no_samples_at_probe'
            assert probe['neighborhood']['mean'] is None
        else:
            assert dry['series'][0][2] is None and dry['global_min'] is None
    wet = _query(tmp_path, query, point_m=[0, 0, 0], radius_m=.25)
    assert wet['has_valid_samples'] and wet['valid_sample_count'] == 1
    assert wet.get('status') != 'no_samples_at_probe'
    if query == 'probe':
        assert wet['spatial_probe']['neighborhood']['mean'] == 0.
    else:
        assert wet['series'][0][2] == 0.


def test_contact_scope_counts_steps_not_bodies(tmp_path):
    directory = tmp_path / 'run/output'
    directory.mkdir(parents=True)
    (directory / 'rigid_contact_summary.csv').write_text(
        'step,time_s,body_index,body_name,phase,fn_z_n\n'
        '1,.1,0,gate,total,5\n1,.1,1,wall,total,8\n4,.4,0,gate,total,1\n', encoding='utf8')
    args = dict(source_path='run', resolution='every_step', mode='summary_time_series')
    direct = dict(
        mode='summary_time_series',
        source='rigid_contact_summary_csv',
        csv_path='run/output/rigid_contact_summary.csv',
    )
    precision_cad._contact_coverage(tmp_path, args, direct)
    assert direct['spatial_scope'] == 'rigid_body_total_reaction'
    assert direct['sampled_step_count'] == 2 and direct['temporal_sampling'] == 'every_step'
    assert '整刚体' in direct['summary']
    if precision_cad.available():
        for filters, count in (({}, 2), (dict(bodies=['wall']), 1)):
            result = precision_cad.invoke(tmp_path, 'query_solver_contact_forces', {**args, **filters})
            assert result['ok'] and result['spatial_scope'] == 'rigid_body_total_reaction'
            assert result['sampled_step_count'] == count and result['temporal_sampling'] == 'every_step'
            assert '整刚体' in result['summary']
    result = dict(mode='summary_time_series', group_by='body', frame_count=3)
    precision_cad._contact_coverage(tmp_path, dict(face_ids=['gate:end']), result)
    assert result['spatial_scope'] == 'face_group_local_contact'
    assert result['sampled_step_count'] == 3 and result['temporal_sampling'] == 'snapshots'


def test_development_fallback_preserves_selected_frame(tmp_path, monkeypatch):
    client = Client()
    client.manifest['solver'] = dict(id='mpm.unified.implicit')
    for step in (0, 3, 5):
        sample = client.add('water', 'water' + str(step), dict(time=step / 10, step=step))
        sample['field_ids'] = ['velocity']
        sample['representations'][0].update(format_version='1.0.0', field_ids=['velocity'])
    client.manifest['datasets'][0]['fields'] = [dict(id='velocity', association=dict(spatial=True))]
    monkeypatch.setattr(precision_cad, 'independent', lambda: False)
    monkeypatch.setattr(precision_cad, 'available', lambda: True)

    def missing_legacy(*_):
        raise FileNotFoundError('reader.json')

    monkeypatch.setattr(native_results, 'show', missing_legacy)
    reply = tools._show_result(tmp_path, dict(dataset_id='water', field_id='velocity', frame_index=2),
                               client, 'job', dict(kind='unified-local-run'), None)
    assert reply['ok'] and reply['selected_frame_path'] == reply['dual_phase_series']['selected_frame_path']
    frame = tmp_path / reply['selected_frame_path']
    assert frame.name == '000002.json'
    assert json.loads(frame.read_text(encoding='utf8'))['sample_ids']['water'] == 'water5'
    series = json.loads(Path(reply['dual_phase_series']['series_path']).read_text(encoding='utf8'))
    assert series['selected_frame_path'] == reply['selected_frame_path']
