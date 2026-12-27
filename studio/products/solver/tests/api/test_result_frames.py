import numpy as np
import pytest

from tianix_solver_api.result_frames import frame_catalog, read_frame


def test_missing_fields_are_unavailable_instead_of_zero(tmp_path):
    frame = tmp_path / 'solid_0000.npz'
    np.savez(frame, x=[[0., 0., 0.]], v=[[3., 4., 0.]], time=.003)
    assert [f['key'] for f in frame_catalog([frame])['fields']] == [
        'velocity_magnitude', 'velocity_x', 'velocity_y', 'velocity_z'
    ]
    result = read_frame(frame)
    assert result['points'][0]['velocity_magnitude'] == 5
    assert result['points'][0]['velocity_x'] == 3
    assert result['points'][0]['velocity_y'] == 4
    assert result['points'][0]['velocity_z'] == 0
    assert 'pressure' not in result['points'][0]
    assert 'displacement_magnitude' not in result['points'][0]
    assert result['time'] == .003


def test_fields_are_available_only_when_present_in_all_frames(tmp_path):
    first, second = tmp_path / 'first.npz', tmp_path / 'second.npz'
    np.savez(first, x=[[0., 0., 0.]], pressure=[1.], time=.001)
    np.savez(second, x=[[0., 0., 0.]], time=.002)
    catalog = frame_catalog([first, second])
    assert catalog['fields'] == []
    assert [f['time'] for f in catalog['frames']] == [.001, .002]


def test_large_frame_sampling_preserves_full_bounds_and_vector_displacement(tmp_path):
    frame = tmp_path / 'large.npz'
    x = np.column_stack((np.arange(20001), np.zeros(20001), np.zeros(20001)))
    np.savez(frame, x=x, displacement=np.tile([3., 4., 0.], (20001, 1)), time=0.)
    assert [f['key'] for f in frame_catalog([frame])['fields']] == [
        'displacement_magnitude', 'displacement_x', 'displacement_y', 'displacement_z'
    ]
    result = read_frame(frame)
    assert len(result['points']) == 10000
    assert result['points'][-1]['particle_id'] == 20000
    assert result['bounding_box'][1][0] == 20000
    assert result['points'][0]['displacement_magnitude'] == 5.
    assert result['points'][0]['displacement_x'] == 3.
    assert result['points'][0]['displacement_y'] == 4.
    assert result['points'][0]['displacement_z'] == 0.


def test_invalid_field_cannot_be_colored_as_a_real_result(tmp_path):
    frame = tmp_path / 'invalid.npz'
    np.savez(frame, x=[[0., 0., 0.]], pressure=[np.nan])
    with pytest.raises(ValueError, match='无效'):
        read_frame(frame)


def test_mixed_result_keeps_both_phases_and_uses_only_shared_fields(tmp_path):
    from tianix_solver_api.result_frames import grouped_catalog, read_group
    from tianix_solver_api.legacy_results import frame_groups
    for index in range(2):
        np.savez(tmp_path / f'water_{index:06d}.npz', x=[[1., 0., 0.]], v=[[0., 0., 1.]], pressure=[2.], time=index*.001)
        np.savez(tmp_path / f'solid_{index:06d}.npz', x=[[-1., 0., 0.]], v=[[0., 0., 0.]], displacement=[.1], time=index*.001)
    groups = frame_groups(tmp_path)
    assert len(groups) == 2
    catalog = grouped_catalog(groups)
    assert [field['key'] for field in catalog['fields']] == [
        'velocity_magnitude', 'velocity_x', 'velocity_y', 'velocity_z'
    ]
    result = read_group(groups[1])
    assert result['total_points'] == 2
    assert [point['phase'] for point in result['points']] == ['water', 'solid']
    assert result['bounding_box'] == [[-1., 0., 0.], [1., 0., 0.]]
    assert 'pressure' not in result['points'][1]
    water = grouped_catalog(frame_groups(tmp_path, 'water'))
    assert 'pressure' in [field['key'] for field in water['fields']]
    with pytest.raises(ValueError):
        frame_groups(tmp_path, 'made-up-phase')


def test_mismatched_material_times_cannot_be_merged(tmp_path):
    from tianix_solver_api.result_frames import grouped_catalog, read_group
    first, second = tmp_path / 'water_000.npz', tmp_path / 'solid_000.npz'
    np.savez(first, x=[[0., 0., 0.]], time=0.)
    np.savez(second, x=[[1., 0., 0.]], time=.1)
    with pytest.raises(ValueError, match='时间不一致'):
        grouped_catalog([[first, second]])
    with pytest.raises(ValueError, match='时间不一致'):
        read_group([first, second])


def test_native_coupled_frame_does_not_drop_solid_or_duplicate_water(tmp_path):
    from tianix_solver_api.result_frames import grouped_catalog, read_group
    from tianix_solver_api.legacy_results import frame_groups, result_phases
    np.savez(tmp_path / 'coupled_000.npz', solid_x=[[-1., 0., 0.]], solid_v=[[0.,0.,0.]], solid_displacement=[.1], water_x=[[1., 0., 0.]], water_v=[[0.,0.,1.]], water_pressure=[2.], time=.001)
    np.savez(tmp_path / 'water_000.npz', x=[[1., 0., 0.]], v=[[0.,0.,1.]], pressure=[2.], time=.001)
    assert result_phases(tmp_path) == ['water', 'solid']
    result = read_group(frame_groups(tmp_path)[0])
    assert result['total_points'] == 2
    assert {point['phase'] for point in result['points']} == {'water', 'solid'}
    assert [f['key'] for f in grouped_catalog(frame_groups(tmp_path, 'solid'))['fields']] == [
        'velocity_magnitude', 'velocity_x', 'velocity_y', 'velocity_z', 'displacement_magnitude'
    ]
