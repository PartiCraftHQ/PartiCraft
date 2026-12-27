"""Full original result display through the installed CPU VTK/SDK, no solve."""
import io
import json
from pathlib import Path

import numpy as np
import pytest

from test_native_results import PublicClient
from tianix_solver_mcp import full_results, integration_tools, native_geometry, native_results as results, result_sources
from tianix_solver_sdk.integration import SolverIntegrationClient

pytestmark = pytest.mark.usefixtures('public_cpu_reader')


class FullClient(PublicClient):
    def __init__(self, directory, mode='appended', count=2):
        super().__init__(count)
        from vtkmodules.util.numpy_support import numpy_to_vtk
        from vtkmodules.vtkCommonCore import vtkPoints
        from vtkmodules.vtkCommonDataModel import vtkUnstructuredGrid
        from vtkmodules.vtkIOXML import vtkXMLUnstructuredGridWriter

        self.locations = {}
        self.fields.append(
            dict(id='water.mass', unit='kg', shape=[], components=['value'], association=dict(spatial=True))
        )
        for field, key, association in (
            (self.fields[0], 'Points', 'Points'),
            (self.fields[1], 'pressure', 'PointData'),
            (self.fields[2], 'mass', 'PointData'),
        ):
            field['shape'] = [3] if association == 'Points' else []
            field['semantics'] = dict(source_key=key, source_association=association)
        for index, sample in enumerate(self.samples):
            points = vtkPoints()
            points.SetData(
                numpy_to_vtk(
                    np.array([[0.0, 0.0, index], [0.01, 0.02, index], [0.02, 0.03, index]], dtype=np.float64),
                    deep=True,
                )
            )
            grid = vtkUnstructuredGrid()
            grid.SetPoints(points)
            for name, array in [('pressure', np.array([20.0, 40.0, 60.0])), ('mass', np.array([1.0, 2.0, 3.0]))]:
                native = numpy_to_vtk(array, deep=True)
                native.SetName(name)
                grid.GetPointData().AddArray(native)
            writer = vtkXMLUnstructuredGridWriter()
            output = directory / (str(index) + '.vtu')
            writer.SetFileName(str(native_geometry.fs_path(output)))
            writer.SetInputData(grid)
            if mode == 'ascii':
                writer.SetDataModeToAscii()
            else:
                writer.SetDataModeToAppended()
            assert writer.Write()
            reference = self.asset(output.read_bytes())
            self.locations[reference['artifact_id']] = output
            sample['field_ids'] = [field['id'] for field in self.fields]
            sample['representations'] = [
                dict(
                    format_id='mpm.native.vtu',
                    format_version='1.0.0',
                    lossy=False,
                    artifact=reference,
                    field_ids=sample['field_ids'],
                    metadata=dict(entity_count=3),
                )
            ]
            if mode == 'npz':
                stream = io.BytesIO()
                np.savez(
                    stream,
                    x=np.array([[0.0, 0.0, index], [0.01, 0.02, index], [0.02, 0.03, index]]),
                    pressure=np.array([20.0, 40.0, 60.0]),
                    mass=np.array([1.0, 2.0, 3.0]),
                )
                original = directory / (str(index) + '.npz')
                native_geometry.fs_path(original).write_bytes(stream.getvalue())
                reference = self.asset(stream.getvalue())
                self.locations[reference['artifact_id']] = original
                self.fields[0]['semantics'] = dict(source_key='x')
                sample['representations'] = [
                    dict(
                        format_id='mpm.native.npz',
                        format_version='1.0.0',
                        lossy=False,
                        artifact=reference,
                        field_ids=sample['field_ids'],
                        metadata=dict(phase='water', entity_count=3),
                    )
                ]

    def local_artifact_location(self, reference):
        return self.locations.get(reference['artifact_id'])


@pytest.mark.parametrize('mode', ['ascii', 'appended', 'npz'])
def test_default_displays_every_original_point_and_only_decodes_requested_frame_field(tmp_path, mode):
    client = FullClient(tmp_path, mode)
    path, catalog, frame = results.prepare(tmp_path, {}, client, 'job-public')
    assert not client.previews and catalog['display_mode'] == 'full' and catalog['display_budget'] is None
    assert path.parent.name.endswith('-full-v1') and frame['preview']['display_count'] == frame['preview']['source_count'] == 3
    assert len(client.downloads) == 1 and client.downloads[0] == client.samples[-1]['representations'][0]['artifact']['artifact_id']
    assert not Path(catalog['samples'][0]['cache_path']).exists(), 'An initial display does not scan other numeric frames'
    with np.load(frame['decoded_point_cloud_path'], allow_pickle=False) as arrays:
        metadata = json.loads(str(arrays['_metadata'].item()))
        assert set(metadata['field_arrays']) == {'water.pressure'}
        assert metadata['cloud']['entity_ids'] == [0, 1, 2]
        assert 'not native particle_id' in metadata['cloud']['entity_id_scope']
        np.testing.assert_array_equal(arrays['field_0'], [20.0, 40.0, 60.0])


def test_full_cache_is_distinct_from_explicit_sampled_view(tmp_path):
    client = FullClient(tmp_path)
    old, sampled, _ = results.prepare(tmp_path, dict(display_budget=10), client, 'job-public')
    path, _catalog, frame = results.prepare(tmp_path, {}, client, 'job-public')
    assert sampled['display_mode'] == 'sampled' and old.parent != path.parent
    assert frame['preview']['display_count'] == 3


def test_studio_result_tool_ignores_a_legacy_sampling_option(tmp_path, monkeypatch):
    client = FullClient(tmp_path)
    monkeypatch.setattr(integration_tools.engineering, 'reconcile', lambda _root: None)
    monkeypatch.setattr(
        results,
        'show_prepared',
        lambda _root, _args, _path, catalog, frame, _wait: dict(
            mode=catalog['display_mode'], count=frame['preview']['display_count']
        ),
    )
    result = integration_tools._show_result(tmp_path, dict(display_budget=1), client, 'job-public', None, None)
    assert result['mode'] == 'full' and result['count'] == 3
    assert not client.previews


def test_lazy_original_hash_error_is_explicit_and_never_uses_preview(tmp_path):
    client = FullClient(tmp_path)
    _, catalog, _ = results.prepare(tmp_path, {}, client, 'job-public')
    original = client.locations[client.samples[0]['representations'][0]['artifact']['artifact_id']]
    original.write_bytes(b'changed original fixture')
    with pytest.raises(ValueError, match='SHA-256'):
        full_results.ensure(Path(catalog['samples'][0]['full_source_request']), 'water.mass')
    assert not client.previews and not Path(catalog['samples'][0]['cache_path']).exists()


def test_current_public_sdk_uses_authenticated_local_original_metadata_without_reading_other_frames(tmp_path, monkeypatch):
    client = SolverIntegrationClient('https://synthetic.invalid', 'synthetic-unused-key', 'owned-workspace')
    solver = dict(id='mpm', version='2.1.0', build='same-build')
    reference = dict(artifact_id='original-asset', sha256='a' * 64)
    manifest = dict(
        job_id='owned-job',
        provenance=dict(solver=solver, input_digest='b' * 64),
        artifacts=[dict(**reference, display_name='original.vtu', size_bytes=100)],
    )
    detail = dict(
        protocol='tianix-solver-integration/1.0.0',
        workspace_path=str(tmp_path),
        result_path=str(tmp_path / 'results/owned-job'),
        public_job=dict(
            job_id='owned-job',
            status='succeeded',
            workspace_id='owned-workspace',
            solver=solver,
            input_digest='b' * 64,
        ),
    )

    class Ledger:
        def __init__(self, *_):
            pass

        def job_detail(self, job_id):
            assert job_id == 'owned-job'
            return detail

    monkeypatch.setattr(result_sources, 'SolverApiClient', Ledger)
    reader = result_sources.local_original_reader(client, manifest)
    location = reader.local_artifact_location(reference)
    assert location == tmp_path / 'results/owned-job/original-asset/original.vtu'
    assert not location.exists(), 'Locating metadata did not download or scan a numeric source'
