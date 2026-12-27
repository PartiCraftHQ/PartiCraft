"""Q-007/Q-009 host defaults and presentation retain explicit user choices."""
from copy import deepcopy

import pytest

from tianix_solver_mcp import integration_tools, native_results
from test_integration_tools import setup
from test_native_results import PublicClient, no_background_prefetch

pytestmark = pytest.mark.usefixtures('public_cpu_reader')


def test_defaults_fill_unset_values_without_mutating_input():
    source = dict(grid={}, solver=dict(total_time=.1))
    before = deepcopy(source)
    result, applied = integration_tools._performance_defaults(source)
    assert source == before
    assert result['output']['frame_count'] == 50
    assert result['output']['solid_output_fields'] == ['displacement', 'velocity', 'stress', 'strain', 'plastic_strain']
    assert result['output']['water_output_fields'] == ['displacement', 'velocity', 'pressure']
    assert result['boundary']['fixed_planes'] == [dict(plane=a+s, axes=[a]) for a in 'xyz' for s in ('min', 'max')]
    assert applied['output.frame_count'] == 50
    assert integration_tools._performance_defaults(result) == (result, {})


@pytest.mark.parametrize('output,solver,boundary', [
    (dict(frame_count=7, solid_output_fields=['stress'], water_output_fields=[]), {}, dict(fixed_planes=[])),
    (dict(frame_count=None), dict(output_stride=3), dict(fixed_planes=[dict(plane='zmin', axes=['z'])])),
    ({}, dict(output_stride=2), {}),
    (None, {}, None),
    (dict(solid_output_fields=None), {}, {}),
])
def test_explicit_values_are_preserved(output, solver, boundary):
    source = dict(grid={}, output=output, solver=solver, boundary=boundary)
    before = deepcopy(source)
    result, _ = integration_tools._performance_defaults(source)
    assert source == before and result['boundary'] == boundary and result['solver'] == solver
    if isinstance(output, dict):
        for key, value in output.items(): assert result['output'][key] == value
        if 'output_stride' in solver and 'frame_count' not in output:
            assert 'frame_count' not in result['output']
        if output.get('solid_output_fields', True) is None:
            assert result['output']['water_output_fields'] is None
    else:
        assert result['output'] is None


def test_explicit_water_outlet_is_not_closed_by_default():
    result, _ = integration_tools._performance_defaults(dict(grid={}, water=dict(outlet_planes=['XMAX'])))
    assert len(result['boundary']['fixed_planes']) == 5
    assert 'xmax' not in [p['plane'] for p in result['boundary']['fixed_planes']]


def test_validation_receipt_and_saved_input_disclose_defaults(setup):
    root, client = setup
    result = integration_tools.invoke(root, 'validate_solver_input', dict(parameters=dict(grid={})))
    assert result['performance_defaults']['output.frame_count'] == 50
    assert 'including t=0 and t=T' in result['default_policy']['frame_count']
    assert client.requests[-1]['document']['parameters']['output']['frame_count'] == 50


def test_catalog_hides_transport_fields_but_keeps_original_data(tmp_path, monkeypatch):
    client = PublicClient(1)
    client.manifest['provenance'] = dict(solver=dict(id='mpm.partitioned.solid-water'))
    before = deepcopy(client.manifest)
    _, catalog, frame = native_results.prepare(tmp_path, dict(display_budget=100), client, 'job-public')
    assert [field['id'] for field in catalog['dataset']['fields']] == ['water.pressure']
    assert catalog['samples'][0]['field_ids'] == ['water.pressure']
    assert client.manifest == before
    assert 'water.position' in client.previews[0]['field_ids']
    import json
    from pathlib import Path
    cloud = json.loads(Path(frame['point_cloud_path']).read_text())
    assert cloud['positions'] and cloud['entity_ids'] and 'water.position' in cloud['fields']
    _, explicit, _ = native_results.prepare(tmp_path, dict(display_budget=100, field_id='water.position'), client, 'job-public')
    assert {field['id'] for field in explicit['dataset']['fields']} == {'water.position', 'water.pressure'}


def test_plastic_fields_only_appear_if_published():
    names = ['solid.position', 'solid.displacement', 'solid.velocity', 'solid.stress', 'solid.strain',
             'solid.epbar', 'solid.equivalent_plastic_strain', 'solid.volume', 'solid.porosity',
             'water.pressure', 'water.reference_pressure', 'water.velocity', 'water.displacement']
    dataset = dict(fields=[dict(id=name) for name in names])
    visible = {field['id'] for field in native_results._display_fields(dataset, solver_id='mpm.partitioned.solid-water')}
    assert visible == set(names) - {'solid.position', 'solid.volume', 'solid.porosity', 'water.reference_pressure', 'solid.epbar'}
    assert native_results._display_fields(dict(fields=[dict(id='temperature')])) == [dict(id='temperature')]
