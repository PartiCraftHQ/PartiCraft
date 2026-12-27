"""Preprocessing preview built from the exact validated solver input."""
import json
from pathlib import Path
import struct
import sys

import numpy as np
import pytest

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'packages/preprocessing/src'))

from tianix_solver_mcp import input_preview  # noqa: E402


@pytest.mark.parametrize('value', [3, 2, 0, -1, True, [1, 0, 1], [1.5, 2, 3]])
def test_preview_cannot_reinterpret_invalid_particle_counts(value):
    with pytest.raises(ValueError):
        input_preview._per_axis(value)


@pytest.mark.parametrize('value,expected', [(1, (1,1,1)), (8, (2,2,2)), (27, (3,3,3)), ([3,3,3], (3,3,3)), ([2,3,4], (2,3,4))])
def test_preview_counts_follow_published_total_or_axis_semantics(value, expected):
    assert input_preview._per_axis(value) == expected


def cube_stl(path, lo, hi):
    """Closed axis-aligned box as a binary STL with 12 triangles."""
    x0, y0, z0 = lo
    x1, y1, z1 = hi
    v = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
         (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
             (2, 3, 7), (2, 7, 6), (1, 2, 6), (1, 6, 5), (3, 0, 4), (3, 4, 7)]
    data = bytearray(80) + struct.pack('<I', len(faces))
    for face in faces:
        data += struct.pack('<3f', 0, 0, 0)
        for index in face:
            data += struct.pack('<3f', *v[index])
        data += struct.pack('<H', 0)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(data))


def parameters(**extra):
    value = {'grid': {'origin': [0, 0, 0], 'nx': 10, 'ny': 10, 'nz': 10, 'Lx': 1.0, 'Ly': 1.0, 'Lz': 1.0},
             'particles': {'enabled': True, 'npp_cell': 8},
             'contact': {'bodies': [{'name': 'Part', 'type': 'deformable',
                                     'geometry': {'shape': 'mesh', 'file': 'models/part.stl'}},
                                    {'name': 'Jaw', 'type': 'rigid',
                                     'geometry': {'shape': 'box', 'bounds': [0, 0, 0, 1, 1, 1]}}]}}
    value.update(extra)
    return value


def test_mesh_body_particles_match_the_solver_input_and_skip_rigid_bodies(tmp_path):
    cube_stl(tmp_path / 'models/part.stl', (0.2, 0.2, 0.2), (0.6, 0.6, 0.6))
    path, manifest = input_preview.build(tmp_path, parameters(), validation_id='v1', input_path='inputs/x.json')
    assert path == tmp_path / path.relative_to(tmp_path) and path.is_file()
    assert manifest['grid']['cell_count'] == 1000
    # 4 x 4 x 4 cells inside the part, 2 x 2 x 2 particles each; the rigid jaw adds none.
    assert manifest['particles']['count'] == 512
    assert manifest['validation']['volume_relative_error'] == pytest.approx(0, abs=1e-6)
    positions = np.load(path.parent / manifest['particles']['positions'])
    assert positions.min() > 0.2 and positions.max() < 0.6
    source = manifest['source']
    assert source['kind'] == 'solver_input' and source['objects'] == []
    assert source['validation_id'] == 'v1' and len(source['input_sha256']) == 64


def test_non_uniform_grid_is_not_guessed(tmp_path):
    assert input_preview.build(tmp_path, {'grid': {'inp': 'mesh.inp'}}, validation_id='v', input_path='x') is None


def test_too_many_candidates_keeps_the_grid_without_particles(tmp_path, monkeypatch):
    cube_stl(tmp_path / 'models/part.stl', (0.2, 0.2, 0.2), (0.6, 0.6, 0.6))
    monkeypatch.setattr(input_preview, 'MAX_CANDIDATES', 10)
    _, manifest = input_preview.build(tmp_path, parameters(), validation_id='v', input_path='x')
    assert manifest.get('particles') is None
    assert manifest['source']['particles_omitted'] is True


def test_missing_mesh_file_is_reported(tmp_path):
    with pytest.raises(ValueError, match='找不到变形体'):
        input_preview.build(tmp_path, parameters(), validation_id='v', input_path='x')


def test_preview_tool_rebuilds_the_preview_of_an_already_submitted_job(tmp_path, monkeypatch):
    from tianix_solver_mcp import integration_tools as tools
    cube_stl(tmp_path / 'models/part.stl', (0.2, 0.2, 0.2), (0.6, 0.6, 0.6))
    envelope = tmp_path / 'inputs/solver-input-1.json'
    envelope.parent.mkdir()
    envelope.write_text(json.dumps({'document': {'parameters': parameters()}}), encoding='utf-8')
    tools._save(tmp_path, {'validations': {'validation-1': {'input_path': str(envelope)}},
                           'jobs': {'job-1': {'validation_id': 'validation-1'}}})
    result = tools.invoke(tmp_path, 'show_solver_input_preview', {'job_id': 'job-1'})
    assert result['ok'] and result['validation_id'] == 'validation-1'
    assert result['particles'] == 512 and Path(result['manifest_path']).is_file()
    assert 'show_solver_input_preview' in tools.NAMES


def test_solid_case_box_uses_box_relative_particle_centres(tmp_path):
    parameters = {
        'grid': {'kind': 'uniform', 'cells': [4, 4, 4], 'lengths_m': [1, 1, 1]},
        'mpm': {'initial': {'kind': 'box', 'bounds_m': [.03, .05, .07, .41, .43, .45], 'npp_cell': 8}},
    }
    path, manifest = input_preview.build(
        tmp_path, parameters, validation_id='v', input_path='x', solver_id='mpm.implicit.solid')
    assert manifest['grid']['cell_count'] == 64
    assert manifest['particles']['count'] == 27
    positions = np.load(path.parent / manifest['particles']['positions'])
    assert not (path.parent / 'preview').exists()
    assert positions[0] == pytest.approx([.0925, .1125, .1325])
    assert positions[-1] == pytest.approx([.3425, .3625, .3825])
