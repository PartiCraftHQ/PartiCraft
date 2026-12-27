import numpy as np
import pytest

from particraft_preprocessing import generate_discretization
from particraft_preprocessing import resources


def test_resource_estimate_scales_disk_but_streaming_memory_is_bounded():
    small = {name: np.linspace(0, 1, 11) for name in 'xyz'}
    large = {name: np.linspace(0, 1, 101) for name in 'xyz'}
    a = resources.estimate_generation(small, (2, 2, 2))
    b = resources.estimate_generation(large, (2, 2, 2))
    assert a['candidate_count'] == 8000 and b['candidate_count'] == 8_000_000
    assert b['estimated_disk_bytes'] > a['estimated_disk_bytes'] * 100
    assert b['estimated_peak_memory_bytes'] < 256 * 2**20
    assert b['warnings'] and not a['warnings']


@pytest.mark.parametrize('resource', ['memory', 'disk'])
def test_insufficient_resources_stop_before_classification_or_publication(tmp_path, monkeypatch, resource):
    import particraft_preprocessing.generate as module
    calls = []
    def preflight(estimate, output):
        return resources.check_generation_resources(estimate, output,
            available_bytes=1 if resource == 'memory' else 16 * 2**30,
            free_disk_bytes=1 if resource == 'disk' else 16 * 2**30)
    monkeypatch.setattr(module, 'check_generation_resources', preflight)
    with pytest.raises((MemoryError, OSError), match='内存|磁盘'):
        generate_discretization(tmp_path, {name: [0., 1.] for name in 'xyz'},
            lambda points: calls.append(len(points)), source={})
    assert not calls and not list(tmp_path.iterdir())


def test_default_preview_is_bounded_without_dropping_engineering_particles(tmp_path):
    axis = np.arange(42, dtype=float)
    manifest = generate_discretization(tmp_path, {name: axis for name in 'xyz'},
        lambda points: np.ones(len(points), dtype=bool), source={}, particles_per_axis=(1, 1, 1))
    assert manifest['particles']['count'] == 41**3
    assert manifest['preview']['particle_display_count'] == resources.DEFAULT_DISPLAY_BUDGET
    assert manifest['preview']['grid_display_edge_count'] == resources.DEFAULT_DISPLAY_BUDGET
    positions = np.load(tmp_path / 'positions.npy')
    ids = np.load(tmp_path / 'preview/particle_ids.npy')
    assert len(positions) == 41**3 and ids[0] == 0 and ids[-1] == len(positions) - 1
    np.testing.assert_array_equal(np.load(tmp_path / 'preview/particle_positions.npy'), positions[ids])
    assert manifest['resource_estimate']['memory_check'] in ('passed', 'unavailable')


def test_axis_allocation_is_checked_before_large_linspace(monkeypatch):
    import particraft_preprocessing.axes as module
    monkeypatch.setattr(resources, 'available_memory_bytes', lambda: 1024)
    with pytest.raises(MemoryError, match='内存'):
        module.build_axis(0., 1., spacing=1e-15)
