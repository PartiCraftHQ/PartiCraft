"""Tiny portable trees test integrity/closure without copying a real runtime."""
import hashlib
import importlib.util
import json
from pathlib import Path
import struct
import subprocess

import pytest

spec = importlib.util.spec_from_file_location('portable_doctor_test', Path(__file__).parents[1] / 'verify-portable.py')
doctor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(doctor)


def put(root, name, content=b'component'):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding='utf-8')


def tiny_asar():
    tree = {'files': {}}
    payload = b''
    for name in doctor.ASAR_UI_FILES:
        node = tree
        parts = name.split('/')
        for part in parts[:-1]: node = node['files'].setdefault(part, {'files': {}})
        node['files'][parts[-1]] = dict(size=1, offset=str(len(payload)))
        payload += b'x'
    raw = json.dumps(tree).encode()
    aligned = (len(raw) + 3) // 4 * 4
    return struct.pack('<4I', 4, aligned + 8, aligned + 4, len(raw)) + raw + b'\0' * (aligned-len(raw)) + payload


def refresh_manifest(app):
    records = [dict(path=path.relative_to(app).as_posix(), bytes=path.stat().st_size,
                    sha256=hashlib.sha256(path.read_bytes()).hexdigest())
               for path in sorted(app.rglob('*')) if path.is_file() and path.name != 'RELEASE-MANIFEST.json']
    write_json(app / 'RELEASE-MANIFEST.json', dict(format='particraft.portable-release/1',
        edition='preprocessing', requires_bootstrap=False, solver_included=False, files=records))


@pytest.fixture
def portable(tmp_path, monkeypatch):
    app, source = tmp_path / 'PartiCraft_V1', tmp_path / 'maintenance'
    monkeypatch.setattr(doctor, 'ROOT', source)
    for name in doctor.REQUIRED_FILES: put(app, name)
    for name in ('__init__.py', 'runtime.py', 'context.py'):
        put(source, 'apps/studio/runtime/particraft_native/' + name)
    runtime = app / 'resources/runtime'
    put(app, 'resources/app.asar', tiny_asar())
    write_json(runtime / 'particraft-distribution.json', dict(edition='preprocessing', submission_available=False, included=['particraft_agent']))
    write_json(runtime / 'python-manifest.json', dict(python='3.13.5', dependencies={'numpy':'2.2.6'}))
    put(source, 'packaging/windows/python-preprocessing.lock', b'numpy==2.2.6\n')
    ref_files = ('solver-reference/reference-manifest.json', 'result-reader/reader.json')
    write_json(source / 'packaging/preprocessing/assets-manifest.json', dict(files={
        name: hashlib.sha256((runtime / name).read_bytes()).hexdigest() for name in ref_files}))
    refresh_manifest(app)
    return app


def codes(report):
    return {item['code'] for item in report['errors']}


def test_complete_tiny_package_passes_without_modifying_any_file(portable):
    before = doctor.inventory(portable)
    result = doctor.verify(portable)
    assert result['ok'], result['errors']
    assert result['checks']['release_manifest']['status'] == 'checked'
    assert result['checks']['compiled_ui']['members'] == list(doctor.ASAR_UI_FILES)
    assert doctor.inventory(portable) == before


@pytest.mark.parametrize('mutation,expected', [('same-size','manifest_sha256_mismatch'), ('longer','manifest_size_mismatch')])
def test_manifest_detects_content_and_size_tampering(portable, mutation, expected):
    path = portable / 'PartiCraft.exe'
    path.write_bytes(b'x' * path.stat().st_size if mutation == 'same-size' else b'changed longer binary')
    result = doctor.verify(portable)
    assert not result['ok'] and expected in codes(result)


def test_unlisted_file_is_detected_even_when_its_name_looks_legitimate(portable):
    put(portable, 'resources/runtime/extra.bin')
    assert 'unlisted_file' in codes(doctor.verify(portable))


def test_critical_runtime_omission_is_detected_even_with_a_rebuilt_manifest(portable):
    (portable / 'resources/runtime/python/Lib/gmsh-4.15.dll').unlink()
    refresh_manifest(portable)
    result = doctor.verify(portable)
    assert 'required_component_missing_or_empty' in codes(result)
    assert any(item.get('path','').endswith('gmsh-4.15.dll') for item in result['errors'])


def test_case_conflict_in_manifest_is_rejected(portable):
    manifest = json.loads((portable / 'RELEASE-MANIFEST.json').read_text())
    entry = next(item for item in manifest['files'] if item['path']=='PartiCraft.exe')
    manifest['files'].append(dict(entry, path='PARTICRAFT.EXE'))
    write_json(portable / 'RELEASE-MANIFEST.json', manifest)
    assert 'release_manifest_failed' in codes(doctor.verify(portable))


def test_whisper_and_ffmpeg_deadweight_are_rejected(portable):
    put(portable, 'resources/runtime/models/whisper-base-q8_0.bin', b'whisper-deadweight')
    put(portable, 'resources/runtime/media/ffmpeg.exe', b'ffmpeg-deadweight')
    refresh_manifest(portable)
    assert 'numerical_engine_or_cuda' in codes(doctor.verify(portable))


def test_legacy_rust_agent_directory_and_tampered_reference_asset_are_rejected(portable):
    put(portable, 'resources/runtime/agent/legacy.exe', b'retired rust binary')
    refresh_manifest(portable)
    assert 'numerical_engine_or_cuda' in codes(doctor.verify(portable))

    (portable / 'resources/runtime/agent/legacy.exe').unlink()
    (portable / 'resources/runtime/agent').rmdir()
    put(portable, 'resources/runtime/result-reader/reader.json', b'tampered-reader')
    refresh_manifest(portable)
    assert 'runtime_locks_failed' in codes(doctor.verify(portable))


def test_windows_case_variation_matches_packaged_executable_spelling(portable):
    original = portable / 'PartiCraft.exe'
    original.rename(original.with_name('particraft.exe'))
    refresh_manifest(portable)
    assert doctor.verify(portable)['ok']


def test_numerical_engine_and_personal_state_are_rejected(portable):
    put(portable, 'resources/runtime/cuda/bin/cudart64_12.dll')
    put(portable, 'data/sessions/sessions.db')
    refresh_manifest(portable)
    result = doctor.verify(portable)
    assert {'numerical_engine_or_cuda','private_or_generated_state'} <= codes(result)


def test_secret_scan_reads_only_external_file_and_never_echoes_value(portable, tmp_path):
    secret = b'private-fixture-secret-value'
    private = put(tmp_path, 'external.env', b'TOKEN='+secret)
    put(portable, 'resources/runtime/extra.bin', secret)
    refresh_manifest(portable)
    result = doctor.verify(portable, secret_file=private)
    assert 'credential_content_found' in codes(result)
    assert secret.decode() not in json.dumps(result)
    assert private.read_bytes() == b'TOKEN='+secret
    assert 'secret_file_must_be_external' in codes(doctor.verify(portable, secret_file=portable/'LICENSE'))


def test_probe_has_only_system_path_and_external_fresh_profile(portable, monkeypatch):
    monkeypatch.setenv('PYTHONHOME','foreign-python')
    monkeypatch.setenv('PYTHONPATH','foreign-packages')
    monkeypatch.setenv('API_KEY','private-fixture-secret-value')
    observed = []
    def run(command, **kwargs):
        env, cwd = kwargs['env'], Path(kwargs['cwd'])
        assert env.get('PYTHONHOME') is None and env.get('PYTHONPATH') is None and 'API_KEY' not in env
        assert not cwd.is_relative_to(portable) and Path(env['LOCALAPPDATA']).is_relative_to(cwd)
        assert command[0] == str(portable/'resources/runtime/python/python.exe')
        assert command[1:5] == ['-I','-B','-X','utf8']
        assert all('Windows' in part or 'WINDOWS' in part for part in env['PATH'].split(';'))
        observed.append(cwd)
        return subprocess.CompletedProcess(command,0,'PARTICRAFT_PORTABLE_PROBE={"ok":true,"errors":[],"modules":{}}\n','')
    monkeypatch.setattr(doctor.subprocess,'run',run)
    result = doctor.verify(portable,probe_runtime=True)
    assert result['ok'],result['errors']
    assert len(observed)==1 and not observed[0].exists()


def test_probe_detects_an_accidental_delivery_write(portable, monkeypatch):
    def probe(*_args):
        put(portable,'accidental-cache.bin')
        return dict(ok=True,errors=[])
    monkeypatch.setattr(doctor,'runtime_probe',probe)
    assert 'delivery_changed_during_runtime_probe' in codes(doctor.verify(portable,probe_runtime=True))


def test_retired_third_party_metadata_is_rejected(portable):
    for rel_path in doctor.RETIRED_THIRD_PARTY:
        target = portable / rel_path
        if target.suffix:
            put(portable, rel_path, b'retired')
        else:
            put(portable, rel_path + '/LICENSE', b'retired')
    refresh_manifest(portable)
    result = doctor.verify(portable)
    assert not result['ok']
    retired_paths = {item.get('path') for item in result['errors'] if item['code'] == 'retired_third_party_metadata'}
    assert retired_paths == set(doctor.RETIRED_THIRD_PARTY)
