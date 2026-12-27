"""Release checks use tiny isolated trees, never an installed application."""
import hashlib
import importlib.util
import json
from pathlib import Path
import zipfile

import pytest

spec = importlib.util.spec_from_file_location('portable_package_test', Path(__file__).parents[1] / 'package-portable.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def put(root, name, data=b'fixture'):
    target = root / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


@pytest.mark.parametrize('names', [
    ['source/A.ts', 'source/a.ts'],
    ['Source/File', 'source/file/child.ts'],
    ['source/file/child.ts', 'SOURCE/FILE'],
    ['a/../b'], ['a/./b'], ['a//b'], [''], ['.'], ['/absolute'],
    ['source/name.'], ['source/name '], ['source/a:b'], ['source\\a'],
    ['source/CON.txt'], ['source/LPT1'], ['source/name?.ts'],
])
def test_windows_unsafe_aliases_and_file_directory_collisions_are_rejected(names):
    with pytest.raises(ValueError):
        module.validate_paths(names)


def test_distinct_normal_windows_paths_are_accepted():
    module.validate_paths(['PartiCraft.exe', 'source/app/file.ts', 'source/app/file.test.ts', 'resources/runtime/python/python.exe'])


@pytest.mark.parametrize('split', [1, 5, 18])
def test_secret_crossing_the_stream_read_boundary_is_detected(tmp_path, split):
    secret = b'unique-private-secret-token'
    target = put(tmp_path, 'runtime.bin', b'a' * (1024 * 1024 - split) + secret + b'padding')
    with pytest.raises(ValueError, match='Credential content'):
        module.scan_secrets(target, {secret})
    module.scan_secrets(target, {b'absent-secret', b''})


def test_nested_process_outputs_are_excluded_without_deleting_a_log_fixture(tmp_path):
    keep = [
        'apps/studio/src/real.test.ts',
        'services/compute-service/tests/fixtures/abaqus_checkout_then_compilation_failure.log',
    ]
    excluded = [
        'apps/studio/artifacts/run/report.json',
        'packages/solver-mcp/deep/pytest-cache-post-deployment/v/cache/nodeids',
        'packages/solver-mcp/deep/.pytest_cache/CACHEDIR.TAG',
        'apps/studio/src/runtime.log',
        'apps/studio/ARTIFACTS/old/report.json',
        'packages/solver-mcp/PYTEST-CACHE-last/v/cache/nodeids',
        'services/config/.ENV.production',
    ]
    for name in keep + excluded:
        put(tmp_path, name)
    copied = {path.relative_to(tmp_path).as_posix() for path in module.exporter.source_files(tmp_path)}
    assert copied == set(keep)


@pytest.fixture
def tiny_release(tmp_path, monkeypatch):
    source = tmp_path / 'source-checkout'
    app = tmp_path / 'compiled-app'
    for name in ('AGENTS.md', 'BUG修复准则.md', '版本交付说明.md', 'README.md'):
        put(source, name)
    put(source, 'particraft-development.json', b'{"edition":"preprocessing"}')
    put(source, 'packaging/windows/mpm-runtime.lock.json', b'{}')
    put(source, 'apps/studio/src/maintained.ts')
    for name in ('__init__.py', 'runtime.py', 'context.py', 'new_module.py'):
        put(source, 'apps/studio/runtime/particraft_native/' + name)
        put(app, 'resources/runtime/studio/particraft_native/' + name)
    put(source, 'apps/studio/artifacts/obsolete.json')
    put(source, 'services/compute-service/tests/fixtures/diagnostic.log')
    put(app, 'PartiCraft.exe')
    put(app, 'resources/app.asar')
    put(app, 'resources/runtime/particraft-distribution.json', b'{"edition":"preprocessing","submission_available":false,"included":["particraft_agent"]}')
    put(app, 'resources/runtime/python/Lib/site-packages/particraft_agent/__main__.py', b'# particraft_agent')
    put(app, 'resources/docs/help.html')
    put(app, 'resources/docs/old-process-report.md')
    monkeypatch.setattr(module, 'ROOT', source)
    monkeypatch.setattr(module.exporter, 'ROOT', source)
    monkeypatch.setattr(module.exporter, 'preprocessing_assets', lambda lock: {'solver-reference/reference-manifest.json': b'{}'})
    return source, app, tmp_path / 'PartiCraft_V1', tmp_path / 'Deliveries/PartiCraft_V1.zip'


def test_small_release_is_complete_and_manifest_matches_the_archive(tiny_release):
    _, app, output, archive = tiny_release
    result = module.package(app, output, archive, 'V1', set())
    assert result['archive'] == str(archive)
    assert result['content_verified'] and not result['requires_bootstrap']
    assert (output / 'source/services/compute-service/tests/fixtures/diagnostic.log').is_file()
    assert (output / 'source/apps/studio/runtime/particraft_native/new_module.py').is_file()
    assert (output / 'resources/runtime/studio/particraft_native/new_module.py').is_file()
    assert not (output / 'source/apps/studio/artifacts').exists()
    assert not (output / 'resources/docs/old-process-report.md').exists()
    manifest = json.loads((output / 'RELEASE-MANIFEST.json').read_text('utf8'))
    development = json.loads((output / 'source/DEVELOPMENT-MANIFEST.json').read_text('utf8'))
    assert 'apps/studio/runtime/particraft_native/new_module.py' in {item['path'] for item in development['files']}
    with zipfile.ZipFile(archive) as bundle:
        assert bundle.testzip() is None
        assert set(bundle.namelist()) == {output.name + '/' + entry['path'] for entry in manifest['files']} | {output.name + '/RELEASE-MANIFEST.json'}
        for entry in manifest['files']:
            assert hashlib.sha256(bundle.read(output.name + '/' + entry['path'])).hexdigest() == entry['sha256']
    assert archive.with_suffix('.zip.sha256').read_text('ascii').startswith(result['sha256'])
    assert not list(output.parent.glob('.particraft-release-*'))


def test_runtime_only_package_keeps_license_and_public_help_outside_source(tiny_release):
    _, app, output, archive = tiny_release
    put(app, 'resources/third_party/LICENSE.txt', b'license fixture')
    module.package(app, output, archive, 'V8', set(), include_source=False)
    manifest = json.loads((output / 'RELEASE-MANIFEST.json').read_text('utf8'))
    assert manifest['maintenance_source_included'] is False
    assert not (output / 'source').exists()
    assert not (output / 'AGENTS.md').exists()
    assert (output / '版本交付说明.md').is_file()
    with zipfile.ZipFile(archive) as bundle:
        prefix = output.name + '/'
        assert not any(member.startswith(prefix + 'source/') for member in bundle.namelist())
        assert bundle.read(prefix + 'resources/third_party/LICENSE.txt') == b'license fixture'
        assert prefix + 'resources/docs/help.html' in bundle.namelist()


def test_failed_secret_check_leaves_no_final_version_or_partial_zip(tiny_release):
    _, app, output, archive = tiny_release
    secret = b'test-only-sensitive-value'
    put(app, 'resources/runtime/blob.bin', secret)
    with pytest.raises(ValueError, match='Credential content'):
        module.package(app, output, archive, 'V1', {secret})
    assert not output.exists() and not archive.exists()
    assert not list(output.parent.glob('.particraft-release-*'))
    assert not list(archive.parent.glob('.particraft-archive-*'))


@pytest.mark.parametrize('kind', ['inside-app', 'archive-inside-output', 'inside-source'])
def test_recursive_packaging_locations_are_refused_before_creating_output(tiny_release, kind):
    source, app, output, archive = tiny_release
    if kind == 'inside-app':
        output = app / 'release'
    elif kind == 'archive-inside-output':
        archive = output / 'self.zip'
    else:
        output = source / 'apps/studio/release'
    with pytest.raises(ValueError, match='outside'):
        module.package(app, output, archive, 'V1', set())
    assert not output.exists() and not archive.exists()


def test_existing_checksum_is_not_overwritten(tiny_release):
    _, app, output, archive = tiny_release
    checksum = put(archive.parent, archive.name + '.sha256', b'previous-delivery')
    with pytest.raises(FileExistsError):
        module.package(app, output, archive, 'V1', set())
    assert checksum.read_bytes() == b'previous-delivery'
    assert not output.exists()


@pytest.mark.parametrize('failed_name', ['archive', 'checksum'])
def test_failed_publication_rolls_back_only_its_new_delivery(tiny_release, monkeypatch, failed_name):
    _, app, output, archive = tiny_release
    checksum = archive.with_suffix('.zip.sha256')
    failed_target = archive if failed_name == 'archive' else checksum
    rename = Path.rename

    def fail_publish(path, target):
        if Path(target) == failed_target:
            raise OSError('simulated destination lock')
        return rename(path, target)

    monkeypatch.setattr(Path, 'rename', fail_publish)
    with pytest.raises(OSError, match='destination lock'):
        module.package(app, output, archive, 'V1', set())
    assert not output.exists() and not archive.exists() and not checksum.exists()
    assert not list(output.parent.glob('.particraft-release-*'))
    assert not list(archive.parent.glob('.particraft-archive-*'))
