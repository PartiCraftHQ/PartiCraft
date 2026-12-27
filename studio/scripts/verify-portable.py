"""Read-only Windows portable-package verification; never bootstraps or downloads.

Run from maintenance source with --app <extracted-package>. --probe-runtime uses
only the packaged interpreter and a temporary profile outside the package. A
normal desktop launch may create its user profile/cache outside the delivery;
this verifier does not launch the desktop or change any delivery file.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import struct
import subprocess
import sys
import tempfile

# The verifier itself can live under <delivery>/source/scripts. Loading its
# maintained helper modules must not create __pycache__ inside that delivery.
sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('portable_verifier_helpers', ROOT / 'scripts/package-portable.py')
packager = importlib.util.module_from_spec(spec)
spec.loader.exec_module(packager)

REQUIRED_FILES = (
    'PartiCraft.exe', 'resources/app.asar', 'LICENSE', 'LICENSES.chromium.html',
    'resources/third_party/licenses/python/gmsh-4.15.2/LICENSE.txt',
    'resources/runtime/particraft-distribution.json', 'resources/runtime/python-manifest.json',
    'resources/runtime/python/Lib/site-packages/particraft_agent/__main__.py',
    'resources/runtime/python/python.exe', 'resources/runtime/python/python313.dll',
    'resources/runtime/python/python313.zip', 'resources/runtime/python/LICENSE.txt',
    'resources/runtime/python/Lib/gmsh-4.15.dll',
    'resources/runtime/studio/particraft_native/__init__.py',
    'resources/runtime/studio/particraft_native/runtime.py', 'resources/runtime/studio/particraft_native/context.py',
    'resources/runtime/solver-reference/reference-manifest.json', 'resources/runtime/result-reader/reader.json',
)
ASAR_UI_FILES = ('.vite/build/main.js', '.vite/build/preload.js', '.vite/renderer/main_window/index.html')
FORBIDDEN_RUNTIME = ('agent', 'solvers', 'solver-bundles', 'cuda', 'mpm-launcher.py', 'agent/staging',
    'python/Lib/site-packages/mpm', 'python/Lib/site-packages/cupy',
    'models/whisper-base-q8_0.bin', 'media/whisper', 'media/ffmpeg.exe', 'media/ffprobe.exe')
RETIRED_THIRD_PARTY = (
    'resources/third_party/NOTICE.html',
    'resources/third_party/dependencies.json',
    'resources/third_party/upstream.json',
    'resources/third_party/agent-runtime',
)
PRIVATE_NAMES = {'credentials.env', 'service.token', 'sessions.db', 'sessions.db-wal', 'sessions.db-shm'}
GENERATED_NAMES = {'.local', '.git', '__pycache__', '.pytest_cache', '.ruff_cache', '.mypy_cache',
                   'artifacts', 'test-results', 'playwright-report', 'coverage', '.bugfix-work', '.particraft', '.mpm-studio'}
PROBE_MODULES = ('numpy', 'scipy', 'vtk', 'gmsh', 'jsonschema', 'particraft_agent', 'particraft_preprocessing',
                 'tianix_solver_sdk', 'tianix_solver_mcp.studio_mcp', 'tianix_compute.server')


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def linked(path):
    return path.is_symlink() or bool(getattr(path.lstat(), 'st_file_attributes', 0)
                                    & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400))


def inventory(app):
    files, directories, links = {}, [], []
    for folder, names, members in os.walk(app, followlinks=False):
        base = Path(folder)
        for name in list(names):
            path = base / name
            relative = path.relative_to(app).as_posix()
            directories.append(relative)
            if linked(path):
                links.append(relative)
                names.remove(name)
        for name in members:
            path = base / name
            relative = path.relative_to(app).as_posix()
            if linked(path):
                links.append(relative)
                continue
            info = path.stat()
            files[relative] = (info.st_size, info.st_mtime_ns)
    return files, directories, links


def asar_ui(path):
    with path.open('rb') as stream:
        raw = stream.read(16)
        if len(raw) != 16:
            raise ValueError('ASAR header is missing')
        _, header_size, _, json_size = struct.unpack('<4I', raw)
        if not 0 < json_size <= 32 * 2**20 or header_size < json_size + 8:
            raise ValueError('ASAR header bounds are invalid')
        tree = json.loads(stream.read(json_size))
    for name in ASAR_UI_FILES:
        item = tree
        for part in name.split('/'):
            item = item.get('files', {}).get(part, {})
        size, offset = item.get('size'), item.get('offset')
        if not isinstance(size, int) or size <= 0 or offset is None:
            raise ValueError('Compiled UI member is missing: ' + name)
        if item.get('unpacked') or int(offset) < 0 or 8 + header_size + int(offset) + size > path.stat().st_size:
            raise ValueError('Compiled UI member has invalid storage: ' + name)
    return list(ASAR_UI_FILES)


def runtime_probe(app, python_version, dependencies):
    """Imports only: no service start, model acquisition, GUI or network call."""
    program = r'''
import importlib, importlib.metadata, json, os, sys
from pathlib import Path
app=Path(sys.argv[1]).resolve()
modules=json.loads(sys.argv[2]);expected=json.loads(sys.argv[3]);version=sys.argv[4]
result={'ok':True,'modules':{},'errors':[]}
def issue(code, **details):
    result['ok']=False;result['errors'].append(dict(code=code,**details))
if '.'.join(map(str,sys.version_info[:3]))!=version:
    issue('python_version_mismatch',actual='.'.join(map(str,sys.version_info[:3])),expected=version)
if not Path(sys.executable).resolve().is_relative_to(app):issue('interpreter_outside_package')
for name in modules:
    try:
        module=importlib.import_module(name)
        origin=getattr(module,'__file__',None)
        result['modules'][name]=str(Path(origin).resolve().relative_to(app)) if origin else 'built-in'
    except Exception as error:
        issue('module_import_failed',module=name,error_type=type(error).__name__,message=str(error)[:500])
for name,wanted in expected.items():
    try:
        actual=importlib.metadata.version(name)
        if actual!=wanted:issue('dependency_version_mismatch',module=name,actual=actual,expected=wanted)
    except importlib.metadata.PackageNotFoundError:issue('dependency_metadata_missing',module=name)
for name,module in list(sys.modules.items()):
    origin=getattr(module,'__file__',None)
    if origin and not Path(origin).resolve().is_relative_to(app):
        issue('module_origin_outside_package',module=name,origin=str(Path(origin).resolve()))
for value in sys.path:
    if value and not Path(value).resolve().is_relative_to(app):issue('search_path_outside_package',path=value)
gmsh=sys.modules.get('gmsh')
if gmsh is not None:
    library=getattr(getattr(gmsh,'lib',None),'_name',None)
    if not library or not Path(library).resolve().is_relative_to(app):issue('gmsh_library_outside_package')
print('PARTICRAFT_PORTABLE_PROBE='+json.dumps(result,ensure_ascii=False))
'''
    with tempfile.TemporaryDirectory(prefix='particraft-portable-verify-') as directory:
        data = Path(directory).resolve()
        if data.is_relative_to(app):
            raise ValueError('Runtime probe data directory must be outside the delivery')
        system = Path(os.environ.get('SystemRoot', r'C:\Windows'))
        env = {key: os.environ[key] for key in ('SystemRoot', 'WINDIR', 'COMSPEC', 'PROCESSOR_ARCHITECTURE', 'PUBLIC')
               if key in os.environ}
        env.update(PATH=os.pathsep.join(str(system / part) for part in ('System32', '.', 'System32/Wbem')),
            TEMP=str(data), TMP=str(data), HOME=str(data), USERPROFILE=str(data),
            APPDATA=str(data / 'Roaming'), LOCALAPPDATA=str(data / 'Local'), PARTICRAFT_PATH_ROOT=str(data / 'agent'),
            PARTICRAFT_RUNTIME_ROOT=str(app / 'resources/runtime'), PARTICRAFT_EDITION='preprocessing',
            PYTHONDONTWRITEBYTECODE='1', PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
        result = subprocess.run([str(app / 'resources/runtime/python/python.exe'), '-I', '-B', '-X', 'utf8', '-c',
            program, str(app), json.dumps(PROBE_MODULES), json.dumps(dependencies), python_version],
            cwd=data, env=env, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=90,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        marker = 'PARTICRAFT_PORTABLE_PROBE='
        line = next((line[len(marker):] for line in reversed(result.stdout.splitlines()) if line.startswith(marker)), None)
        if result.returncode or line is None:
            return dict(ok=False, errors=[dict(code='runtime_probe_process_failed', exit_code=result.returncode)])
        return dict(json.loads(line), data_location='temporary profile outside delivery; removed after probe',
                    environment='isolated; packaged Python only; PATH contains Windows system directories only')


def verify(app, *, probe_runtime=False, secret_file=None):
    app = Path(app).absolute()
    report = dict(format='particraft.portable-verification/1', app=str(app), ok=False, checks={}, errors=[], warnings=[],
        data_policy='Delivery files are read-only. Runtime probe uses an external temporary profile. Normal desktop '
                    'use may create its user profile/cache outside the extracted package; do not package that profile.')
    secrets = set()
    def error(code, path=None, message=None):
        report['errors'].append({key: value for key, value in dict(code=code, path=path, message=message).items() if value is not None})
    def load(path):
        return json.loads(path.read_text(encoding='utf-8-sig'))
    def guarded(name, action):
        try:
            report['checks'][name] = action()
        except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, subprocess.SubprocessError) as exc:
            error(name + '_failed', message=str(exc))
    if not app.is_dir() or linked(app):
        error('invalid_app_directory')
        return report
    app = app.resolve()
    if secret_file:
        private = Path(secret_file).resolve()
        if private.is_relative_to(app):
            error('secret_file_must_be_external')
            return report
        try:
            for line in private.read_text(encoding='utf-8-sig').splitlines():
                value = line.strip()
                if not value or value.startswith('#'): continue
                value = value.split('=', 1)[1] if re.match(r'^[A-Za-z_][A-Za-z0-9_]*\s*=', value) else value
                value = value.strip().strip('"\'')
                if len(value) >= 12: secrets.add(value.encode('utf-8'))
        except OSError:
            error('secret_file_unreadable')
            return report
        if not secrets:
            error('secret_file_has_no_usable_values')
            return report
    files, directories, links = inventory(app)
    for name in links: error('reparse_point_or_symlink', name)
    guarded('windows_paths', lambda: (packager.validate_paths(list(files)), dict(ok=True, files=len(files)))[1])

    def manifest_check():
        path = app / 'RELEASE-MANIFEST.json'
        if not path.is_file():
            report['warnings'].append('release_manifest_absent: whole-package hash/extra-file verification unavailable')
            return dict(status='absent')
        manifest = load(path)
        if (manifest.get('format') != 'particraft.portable-release/1' or manifest.get('edition') != 'preprocessing'
                or manifest.get('requires_bootstrap') is not False or manifest.get('solver_included') is not False):
            raise ValueError('Release manifest does not declare the portable preprocessing edition')
        records = manifest['files']
        if not isinstance(records, list) or not records: raise ValueError('Release manifest files must be nonempty')
        names = [item['path'] for item in records]
        packager.validate_paths(names)
        if 'RELEASE-MANIFEST.json' in names: raise ValueError('Release manifest must not hash itself')
        expected = set(names) | {'RELEASE-MANIFEST.json'}
        for name in sorted(expected - set(files)): error('manifest_member_missing', name)
        for name in sorted(set(files) - expected): error('unlisted_file', name)
        count = 0
        for item in records:
            name = item['path']
            if name not in files: continue
            if type(item.get('bytes')) is not int or item['bytes'] != files[name][0]: error('manifest_size_mismatch', name)
            if not re.fullmatch('[0-9a-f]{64}', str(item.get('sha256', ''))) or sha(app / name) != item['sha256']:
                error('manifest_sha256_mismatch', name)
            count += 1
        return dict(status='checked', members_checked=count, unlisted_files=len(set(files) - expected))
    guarded('release_manifest', manifest_check)
    missing = [name for name in REQUIRED_FILES if not (app / name).is_file() or not (app / name).stat().st_size]
    for name in missing: error('required_component_missing_or_empty', name)
    report['checks']['required_components'] = dict(ok=not missing, required=len(REQUIRED_FILES))
    guarded('compiled_ui', lambda: dict(ok=True, members=asar_ui(app / 'resources/app.asar')))
    runtime = app / 'resources/runtime'
    guarded('native_runtime', lambda: dict(ok=True, members=packager.runtime_assets.verify_native_runtime(
        runtime / 'studio', ROOT / 'apps/studio/runtime')))
    for name in FORBIDDEN_RUNTIME:
        if (runtime / name).exists(): error('numerical_engine_or_cuda', 'resources/runtime/' + name)
    for rel_path in RETIRED_THIRD_PARTY:
        if (app / rel_path).exists(): error('retired_third_party_metadata', rel_path)
    for name in directories + list(files):
        parts = Path(name).parts
        lower = [part.casefold() for part in parts]
        filename = lower[-1]
        if (any(part in GENERATED_NAMES or part.startswith('pytest-cache-') for part in lower)
                or filename in PRIVATE_NAMES or filename.startswith('.env') and filename != '.env.example'
                or filename.endswith(('.pyc', '.pyo', '.secrets.env', '.bak', '.orig', '.rej', '.tmp'))
                or lower[0] in {'data', 'logs', 'userdata', 'profile', 'cache', 'projects'}
                or filename in {'settings.json', 'state.json', 'conversation.json'} and len(parts) == 1
                or filename.endswith('.log') and not (lower[0] == 'source' and 'fixtures' in lower)):
            error('private_or_generated_state', name)
        if name.startswith('resources/runtime/') and (filename.startswith(('cudart', 'cublas', 'nvrtc')) and filename.endswith('.dll')
                or filename.startswith(('cupy-', 'cupy_cuda', 'fastrlock-'))):
            error('numerical_engine_or_cuda', name)
    guarded('distribution', lambda: _distribution(load(runtime / 'particraft-distribution.json')))

    def locks_check():
        checked = []
        assets_manifest = ROOT / 'packaging/preprocessing/assets-manifest.json'
        assets = load(assets_manifest)['files']
        if not isinstance(assets, dict):
            raise ValueError('Preprocessing asset manifest files must be a mapping')
        # Legacy Rust agent/* entries are retired; verify all remaining public preprocessing assets.
        active_assets = {name: digest for name, digest in assets.items() if not name.startswith('agent/')}
        packager.validate_paths(list(active_assets))
        for name, wanted in active_assets.items():
            if not (runtime / name).is_file() or sha(runtime / name) != wanted:
                raise ValueError('Preprocessing asset differs from its locked identity: ' + name)
        return dict(ok=True, archive_lock_identities=checked, preprocessing_asset_hashes=len(active_assets),
                    binary_integrity='per-file RELEASE-MANIFEST hashes; archive lock stamps identify upstream releases')
    guarded('runtime_locks', locks_check)
    dependencies = {}
    def python_check():
        lock = ROOT / 'packaging/windows/python-preprocessing.lock'
        for line in lock.read_text(encoding='utf-8').splitlines():
            if line.strip() and not line.startswith('#'):
                name, version = line.strip().split('==', 1)
                dependencies[name.casefold().replace('_', '-')] = version
        manifest = load(runtime / 'python-manifest.json')
        installed = {name.casefold().replace('_', '-'): version for name, version in manifest['dependencies'].items()}
        for name, wanted in dependencies.items():
            if installed.get(name) != wanted: raise ValueError('Python dependency version differs from lock: ' + name)
        if manifest['python'] != '3.13.5': raise ValueError('Unexpected packaged Python version')
        return dict(ok=True, python=manifest['python'], pinned_dependencies=len(dependencies))
    guarded('python_versions', python_check)
    if secrets:
        for name in files:
            try: packager.scan_secrets(app / name, secrets)
            except ValueError: error('credential_content_found', name)
        report['checks']['secret_scan'] = dict(status='checked', files=len(files))
    else:
        report['checks']['secret_scan'] = dict(status='not_requested')
    if probe_runtime:
        if report['errors']:
            report['checks']['runtime_probe'] = dict(status='not_run_due_to_package_errors')
        else:
            guarded('runtime_probe', lambda: runtime_probe(app, '3.13.5', dependencies))
            probe = report['checks'].get('runtime_probe', {})
            if probe.get('ok') is False:
                for item in probe.get('errors', []): report['errors'].append(item)
            after_files, after_directories, after_links = inventory(app)
            if (after_files, after_directories, after_links) != (files, directories, links):
                error('delivery_changed_during_runtime_probe')
    report['ok'] = not report['errors']
    # Even an unusual secret-bearing filename or exception is never echoed.
    def redact(value):
        if isinstance(value, str):
            for private in secrets: value = value.replace(private.decode('utf-8'), '[REDACTED]')
            return value
        if isinstance(value, list): return [redact(item) for item in value]
        if isinstance(value, dict): return {key: redact(item) for key, item in value.items()}
        return value
    return redact(report)


def _distribution(value):
    if value.get('edition') != 'preprocessing' or value.get('submission_available') is not False:
        raise ValueError('Package must declare preprocessing-only with submission unavailable')
    return dict(ok=True, edition='preprocessing', submission_available=False)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app', type=Path, required=True, help='Extracted package containing PartiCraft.exe')
    parser.add_argument('--probe-runtime', action='store_true', help='Import modules using the packaged isolated Python')
    parser.add_argument('--secret-file', type=Path, help='External .env/raw-value file; never copied or included in output')
    options = parser.parse_args()
    try:
        result = verify(options.app, probe_runtime=options.probe_runtime, secret_file=options.secret_file)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        result = dict(ok=False, errors=[dict(code='verification_unavailable', error_type=type(exc).__name__)])
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result['ok'] else 1)
