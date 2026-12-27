"""Registered PVD full originals remain distinct from saved NPZ subsets."""
import copy
import hashlib
import io
import json
from pathlib import Path
import subprocess

import numpy as np
import pytest

from test_full_results import FullClient
from tianix_solver_mcp import display_sources, full_results, integration_tools, native_geometry, native_results as results

pytestmark = pytest.mark.usefixtures('public_cpu_reader')


class PvdClient(FullClient):
    def __init__(self, directory, count=3, groups='water', coupled=False, poses=False):
        super().__init__(directory, count=count)
        self.vtus = [sample['representations'][0]['artifact'] for sample in self.samples]
        artifacts = []
        self.fields[0]['semantics'] = dict(source_key='x')
        for i, sample in enumerate(self.samples):
            artifacts.append(dict(self.vtus[i], display_name='particles_' + str(i) + '.vtu'))
            stream = io.BytesIO()
            values = dict(x=np.array([[0.0, 0.0, float(i)]]), pressure=np.array([20.0]), mass=np.array([1.0]))
            if poses:
                values.update(
                    body_names=np.array(['plate']),
                    body_center=np.array([[i, 0.1, 0.2]]),
                    rigid_rotation=np.eye(3)[None, ...],
                    time=np.array(sample['coordinates']['time']),
                )
            np.savez(stream, **values)
            reference = self.asset(stream.getvalue())
            path = directory / ('frame_' + str(i) + '.npz')
            path.write_bytes(stream.getvalue())
            self.locations[reference['artifact_id']] = path
            sample['representations'] = [
                dict(
                    format_id='mpm.native.npz',
                    format_version='1.0.0',
                    lossy=False,
                    artifact=reference,
                    metadata=dict(phase='water', entity_count=1),
                )
            ]
            artifacts.append(dict(reference, display_name=path.name))
        pvd = (
            '<VTKFile type="Collection"><Collection>'
            + ''.join(
                '<DataSet timestep="'
                + str(sample['coordinates']['time'])
                + '" group="'
                + groups
                + '" part="0" file="particles_'
                + str(i)
                + '.vtu"/>'
                for i, sample in enumerate(self.samples)
            )
            + '</Collection></VTKFile>'
        )
        self.pvd = self.asset(pvd.encode())
        artifacts.append(dict(self.pvd, display_name='particles.pvd'))
        effective = self.asset(
            json.dumps(dict(parameters=dict(particles=dict(enabled=coupled), water=dict(enabled=True)))).encode()
        )
        artifacts.append(dict(effective, display_name='effective-parameters.json'))
        self.manifest.update(artifacts=artifacts, provenance=dict(effective_parameters=effective))


def test_default_full_source_displays_all_vtu_points_without_relabelling_npz_or_scanning_sequence(tmp_path):
    client = PvdClient(tmp_path)
    manifest = copy.deepcopy(client.manifest)
    originals = {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in client.locations.values()}
    _, catalog, frame = results.prepare(tmp_path, dict(frame_index=0), client, 'job-public')
    assert client.manifest == manifest and catalog['manifest_revision'] == manifest['revision']
    assert json.loads(Path(catalog['manifest_path']).read_text()) == manifest
    assert catalog['dataset']['id'] == 'vtu:water' and catalog['display_source']['kind'] == 'host-derived-pvd-vtu'
    assert frame['preview']['source_count'] == frame['preview']['display_count'] == 3
    assert frame['source_artifact'] == client.vtus[0]
    assert client.downloads.count(client.vtus[0]['artifact_id']) == 1
    assert all(reference['artifact_id'] not in client.downloads for reference in client.vtus[1:])
    assert catalog['samples'][1]['field_availability'] == 'verify-on-selected-read'
    assert not Path(catalog['samples'][1]['cache_path']).exists()
    _, npz, subset = results.prepare(tmp_path, dict(source_format='mpm.native.npz'), client, 'job-public')
    assert npz['dataset']['id'] == 'water' and 'display_source' not in npz
    assert subset['preview']['source_count'] == subset['preview']['display_count'] == 1
    assert npz['samples'][-1]['id'] == client.samples[-1]['id']
    assert all(hashlib.sha256(Path(path).read_bytes()).hexdigest() == checksum for path, checksum in originals.items())


def test_published_sample_reference_resolves_only_exact_matching_pvd_time(tmp_path):
    client = PvdClient(tmp_path)
    _, catalog, frame = results.prepare(tmp_path, dict(sample_id=client.samples[0]['id']), client, 'job-public')
    assert frame['coordinates'] == {'time': 0.0}
    assert catalog['display_source']['original_requested_sample_id'] == client.samples[0]['id']
    client.samples[0]['coordinates']['time'] = 0.005
    with pytest.raises(ValueError, match='同时间'):
        results.prepare(tmp_path, dict(sample_id=client.samples[0]['id']), client, 'job-public')


def test_source_time_matching_allows_public_float_encoding_tolerance_but_not_nearest_frames():
    assert display_sources.same_time({'time': 0.006}, {'time': 0.006 + 1e-15})
    assert not display_sources.same_time({'time': 0.006}, {'time': 0.0061})
    assert not display_sources.same_time({'time': 0.006}, {'time': 0.006, 'frequency': 1})


def test_selected_header_reader_never_imports_numerical_package(tmp_path):
    client = PvdClient(tmp_path)
    helper, installation = full_results.runtime_helper()
    request = tmp_path / 'header-request.json'
    request.write_text(
        json.dumps(
            dict(
                installation=str(installation),
                source_path=str(client.locations[client.vtus[0]['artifact_id']]),
                phase='water',
                published_fields=client.fields,
            )
        )
    )
    script = """import importlib.util,json,sys
class DenyNumerics:
 def find_spec(self,fullname,path=None,target=None):
  if fullname=='mpm' or fullname.startswith('mpm.'): raise AssertionError('Numerical import: '+fullname)
sys.meta_path.insert(0,DenyNumerics())
spec=importlib.util.spec_from_file_location('reader',sys.argv[1]);reader=importlib.util.module_from_spec(spec);spec.loader.exec_module(reader)
print(json.dumps(reader.source_metadata(reader.read_json(sys.argv[2]))))
"""
    completed = subprocess.run(
        [helper['python'], '-I', '-X', 'utf8', '-c', script, helper['worker'], str(request)],
        capture_output=True,
        text=True,
        encoding='utf8',
        timeout=20,
    )
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout)['entity_count'] == 3


def test_common_result_view_routes_explicit_derived_source_with_real_pvd_time(tmp_path, monkeypatch):
    client = PvdClient(tmp_path)
    monkeypatch.setattr(integration_tools, '_result_context', lambda *_: (client, {}, 'job-public', None))
    calls = []
    monkeypatch.setattr(integration_tools, '_show_result', lambda root, args, *_: calls.append(args) or dict(ok=True))
    result = integration_tools.set_result_view(
        tmp_path, dict(dataset_id='vtu:water', field='water.mass', frame='first', phase='water'), {}
    )
    assert result['ok'] and calls[0]['source_format'] == 'mpm.native.vtu'
    assert result['selection']['coordinates'] == {'time': 0.0}
    with pytest.raises(ValueError, match='材料相不匹配'):
        integration_tools.set_result_view(tmp_path, dict(dataset_id='vtu:water', field='water.mass', phase='solid'), {})


@pytest.mark.parametrize('starting', [True, False])
def test_common_view_reports_actual_full_source_identity_while_native_is_pending_or_unavailable(
    tmp_path, monkeypatch, starting
):
    client = PvdClient(tmp_path)
    monkeypatch.setattr(integration_tools, '_result_context', lambda *_: (client, {}, 'job-public', None))
    monkeypatch.setattr(
        integration_tools,
        '_show_result',
        lambda root, args, client, job, *_: results.show(root, dict(args, wait_seconds=0), client, job),
    )
    monkeypatch.setattr(native_geometry, 'start_engine', lambda *_: dict(status='starting' if starting else 'ready'))
    monkeypatch.setattr(native_geometry, 'engine_process_alive', lambda *_: True)
    result = integration_tools.set_result_view(tmp_path, dict(field='water.pressure', frame='first'), {})
    assert result['ok'] is starting and bool(result.get('pending')) is starting
    assert not result.get('display_requested')
    selected = result['selection']
    assert selected['dataset_id'] == 'vtu:water' and selected['sample_id'] != client.samples[0]['id']
    assert selected['sample_id'] == result['display_source']['selected_sample_id']
    assert selected['coordinates'] == {'time': 0.0} and selected['frame_index'] == 0
    assert selected['requested_published_sample']['sample_id'] == client.samples[0]['id']
    assert not (native_geometry.provider_paths(tmp_path, 'native') / 'commands').exists()


def test_full_vtu_keeps_separate_same_time_npz_rigid_pose_source(tmp_path, monkeypatch):
    client = PvdClient(tmp_path, poses=True)
    scene = dict(items=[dict(body_id=0, name='plate')], source=dict(artifact_id='scene', sha256='b' * 64))
    monkeypatch.setattr(results.rigid_results, 'prepare_geometry', lambda *_: scene)
    _, catalog, frame = results.prepare(tmp_path, dict(frame_index=0), client, 'job-public')
    assert catalog['rigid_scene'] == scene and not catalog.get('rigid_diagnostics')
    assert frame['rigid_poses'][0]['center_m'] == [0.0, 0.1, 0.2]
    assert frame['rigid_pose_source']['artifact'] == client.samples[0]['representations'][0]['artifact']
    request = json.loads(Path(catalog['samples'][2]['full_source_request']).read_text())
    request['pose_source']['sample']['coordinates']['time'] = 0.03
    source = Path(catalog['samples'][2]['full_source_request'])
    source.write_text(json.dumps(request))
    with pytest.raises(ValueError, match='时间不一致'):
        full_results.ensure(source, 'water.mass')


def test_multiphase_unnamed_pvd_does_not_guess_material_phase(tmp_path):
    client = PvdClient(tmp_path, groups='', coupled=True)
    _, subset, frame = results.prepare(tmp_path, {}, client, 'job-public')
    assert subset['dataset']['id'] == 'water' and frame['preview']['source_count'] == 1
    _, complete, frame = results.prepare(tmp_path, dict(dataset_id='vtu:points'), client, 'job-public')
    assert complete['dataset']['id'] == 'vtu:points' and frame['preview']['source_count'] == 3
    assert all(
        field['unit'] == 'native:unspecified'
        for field in complete['dataset']['fields']
        if field['id'] != 'points.position'
    )


def test_unknown_or_relabelled_fields_are_not_filled_from_another_raw_array(tmp_path):
    client = PvdClient(tmp_path)
    _, catalog, _ = results.prepare(tmp_path, dict(frame_index=0), client, 'job-public')
    with pytest.raises(ValueError, match='当前样本中不存在'):
        results.prepare(tmp_path, dict(field_id='water.not_published'), client, 'job-public')
    request = json.loads(Path(catalog['samples'][0]['full_source_request']).read_text())
    request['dataset']['fields'][1]['semantics']['source_key'] = 'mass'
    with pytest.raises(ValueError, match='字段.*不一致'):
        display_sources.validate(client, client.manifest, request, tmp_path / 'metadata-recheck', results._asset)


@pytest.mark.parametrize('bad', ['../outside.vtu', 'particles_0.pvtu'])
def test_unsupported_pvd_source_is_diagnostic_and_preserves_published_npz(tmp_path, bad):
    client = PvdClient(tmp_path)
    raw = client.assets[client.pvd['artifact_id']].replace(b'particles_0.vtu', bad.encode())
    reference = client.asset(raw)
    client.manifest['artifacts'] = [
        dict(reference, display_name='particles.pvd')
        if item['artifact_id'] == client.pvd['artifact_id']
        else item
        for item in client.manifest['artifacts']
    ]
    if bad.endswith('.pvtu'):
        item = next(item for item in client.manifest['artifacts'] if item['artifact_id'] == client.vtus[0]['artifact_id'])
        item['display_name'] = bad
    _, catalog, frame = results.prepare(tmp_path, {}, client, 'job-public')
    assert frame['preview']['source_count'] == 1 and catalog['warnings']
    with pytest.raises(ValueError, match='完整VTU来源'):
        results.prepare(tmp_path, dict(source_format='mpm.native.vtu'), client, 'job-public')
