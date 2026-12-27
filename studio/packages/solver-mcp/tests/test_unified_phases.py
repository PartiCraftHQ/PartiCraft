"""Phase identities, physical time and field association for unified MPM."""
import json

import numpy as np
import pytest

from tianix_solver_mcp import integration_tools, native_results, unified_results
from tianix_solver_mcp.full_result_worker import load_unified_snapshot


def make_run(root):
    root.mkdir()
    output = root / 'output'
    output.mkdir()
    coords = np.array([[0.0, 0.0, 0.0], [0.1, 0.0, 0.0], [0.2, 0.0, 0.0]])
    for name, time in [('final', 1.0), ('first', 0.0)]:
        sub = output / name
        sub.mkdir()
        np.savez(
            sub / 'solid_state.npz',
            coordinates=coords,
            velocity=2 * coords,
            displacement=coords,
            time_s=time,
        )
    np.savez(
        output / 'final/water_state.npz',
        coordinates=coords,
        velocity=3 * coords,
        time_s=1.0,
        active=[1, 0, 1],
        mass=[1.0, 1.0, 1.0],
        pressure=np.ones(3),
        pressure_valid=[True] * 3,
    )
    summary = root / 'result.json'
    summary.write_text(
        json.dumps(
            dict(
                schema_version=1,
                solver='coupled',
                state='completed',
                files=dict(other=[path.relative_to(root).as_posix() for path in sorted(output.rglob('*.npz'))]),
            )
        )
    )
    return summary


def test_local_run_matches_only_same_time_and_preserves_active_row_identity(tmp_path):
    summary = make_run(tmp_path / 'run')
    client = unified_results.open_run(tmp_path, summary)
    solid, liquid = client.manifest['datasets']
    assert solid['id'] == 'solid' and liquid['id'] == 'water'
    timeline = native_results.physical_timeline(
        [
            dict(dataset_id=dataset['id'], catalog=dict(samples=dataset['sample_index']['inline']))
            for dataset in (solid, liquid)
        ]
    )
    assert timeline[0]['layer_indices'] == {'solid': 0, 'water': None}
    assert timeline[1]['layer_indices'] == {'solid': 1, 'water': 0}
    assert 'pressure' not in [field['id'] for field in liquid['fields']]
    sample = liquid['sample_index']['inline'][0]
    path = summary.parent / 'output/final/water_state.npz'
    xyz, velocity, ids = load_unified_snapshot(path, liquid, sample, 'velocity')
    assert ids == [0, 2]
    assert xyz[1, 0] == 0.2 and velocity[1, 0] == pytest.approx(0.6)
    with pytest.raises(ValueError, match='实际保存时间'):
        load_unified_snapshot(path, liquid, dict(sample, coordinates=dict(time=0)), 'velocity')
    assert unified_results.reopen(tmp_path, client.source['job_id']).source == client.source


def test_local_import_publishes_via_native_view_even_with_a_desktop_adapter(tmp_path, monkeypatch):
    summary = make_run(tmp_path / 'run')

    class Desktop:
        def workflow(self, route, **_args):
            raise AssertionError(f'Unexpected public workflow route: {route}')

    def show(root, _args, client, job_id):
        assert root == tmp_path and client.results(job_id)['complete']
        return {'applied': True}

    monkeypatch.setattr(native_results, 'show', show)
    monkeypatch.setattr(integration_tools.engineering, 'reconcile', lambda _root: None)
    value = integration_tools.invoke(tmp_path, 'open_solver_result', {'run_result_path': str(summary)}, Desktop())
    assert value['applied'] and value['result_source']['kind'] == 'unified-local-run'
