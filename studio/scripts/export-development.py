"""Export a preprocessing development checkout without numerical solvers."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE_DIRECTORIES = (
    'adapters', 'apps', 'assets', 'contracts', 'docs', 'examples', 'models',
    'packages', 'packaging', 'products', 'scripts', 'services', 'third_party',
)
ROOT_FILES = (
    '.env.example', '.gitignore', 'AGENTS.md', 'CODEX_SETUP.md', 'README.md',
    'PartiCraft.cmd', 'Tianix.cmd', 'package.json', 'pnpm-lock.yaml', 'pnpm-workspace.yaml',
    'tianix.workspace.json', '开发交接说明.md', 'BUG修复准则.md', '版本交付说明.md',
)
# Earlier gallery/style experiments stay in the maintenance checkout, never
# in a source delivery or return package. These are the current UI imports.
SHOWCASE_PREFIX = 'apps/studio/src/assets/showcase/'
SHOWCASE_FILES = frozenset({
    'README.md', 'APPROVED-RENDERS.md',
    *(f'{case}-{theme}-approved.{extension}'
      for case in ('shear', 'wake') for theme in ('light', 'dark')
      for extension in ('webm', 'webp')),
})
GENERATED_DIRECTORIES = {
    'node_modules', 'target', 'out', 'out-preprocessing', 'dist', '.vite', '.git',
    '.venv', 'venv', '__pycache__', '.pytest_cache', '.ruff_cache', '.mypy_cache',
    '.mpm-studio', 'playwright-report', 'test-results', '.local', 'artifacts',
    'coverage', '.cache', '.bugfix-work', 'pytest-cache', 'pytest-memory-cache',
}
FIXTURE_CONTENT_DIRECTORIES = {
    'target', 'out', 'out-preprocessing', 'dist', 'artifacts', 'coverage',
    'playwright-report', 'test-results',
}
PRIVATE_NAMES = {'credentials.env', 'service.token', 'sessions.db', 'sessions.db-wal', 'sessions.db-shm', 'test.secrets.env'}
EXCLUDED_SOURCE_PREFIXES = ('products/solver/public-sdk-patches/', 'packaging/preprocessing/',
                            'services/control/', 'services/agent-runtime/', 'docs/qa/issue-ledger', 'docs/qa/汇总.md',
                            'docs/handoffs/', 'docs/validation-', 'docs/verification-',
                            'docs/next-work-plan.before-', 'docs/bugfix-',
                            'docs/transfer-handoff-', 'docs/qa/codex-task-protocol.md',
                            'docs/history/', 'docs/plans/', 'docs/reviews/', 'docs/testing/',
                            'docs/solver/', 'docs/abaqus-preprocessing-plan.md',
                            'docs/job-manager-plan.md', 'docs/mpm-2.0.0-deployment.md',
                            'docs/quit-lifecycle-2026-10-15.md',
                            'docs/native-discretization-2026-10-15.md')


def process_name(name: str) -> bool:
    name = name.casefold()
    return (name in GENERATED_DIRECTORIES
            or bool(re.search(r'(?:^|[-_])pytest(?:[-_][a-z0-9]+)*[-_]cache(?:[-_].*)?$', name))
            or name.endswith('.egg-info'))


def generated_source_path(relative: str) -> bool:
    fixture = False
    for part in Path(relative).parts:
        name = part.casefold()
        fixture = fixture or name == 'fixtures'
        # Expected artifact/output trees can be formal fixture data. Runtime
        # environments and recognizable caches remain generated everywhere.
        if process_name(name) and not (fixture and name in FIXTURE_CONTENT_DIRECTORIES):
            return True
    return False


def source_path_allowed(relative: str) -> bool:
    if relative.startswith(SHOWCASE_PREFIX) and relative != SHOWCASE_PREFIX:
        return relative[len(SHOWCASE_PREFIX):] in SHOWCASE_FILES
    return not relative.casefold().startswith(EXCLUDED_SOURCE_PREFIXES)


def sha(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def is_link(path: Path) -> bool:
    return bool(path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def source_files(folder: Path):
    for directory, names, files in os.walk(folder, followlinks=False):
        current = Path(directory)
        relative = Path(folder.name) / current.relative_to(folder)
        names[:] = sorted(n for n in names
                          if source_path_allowed((relative / n).as_posix() + '/')
                          and not generated_source_path((relative / n).as_posix())
                          and not is_link(current / n))
        for name in sorted(files):
            path = current / name
            lower = name.casefold()
            if (is_link(path) or lower in PRIVATE_NAMES
                    or (lower.startswith('.env') and lower != '.env.example')
                    or lower.endswith(('.pyc', '.pyo', '.tsbuildinfo', '.tmp', '.bak', '.orig', '.rej', '.secrets.env'))
                    or '.partial-' in lower
                    or (lower.endswith('.log') and 'fixtures' not in {p.casefold() for p in path.relative_to(folder).parts})
                    or lower in {'.mpm-build-cache.json', '.tianix-build-cache.json'}):
                continue
            yield path


def local_secret_values() -> set[bytes]:
    values = set()
    for filename in (ROOT / '.env', ROOT / '.local/data/credentials.env'):
        if not filename.is_file():
            continue
        for line in filename.read_text('utf-8-sig').splitlines():
            key, separator, value = line.partition('=')
            if separator and re.search(r'KEY|TOKEN|SECRET|PASSWORD', key, re.I):
                value = value.strip().strip('\"\'')
                if len(value) >= 12:
                    values.add(value.encode('utf8'))
    return values


def preprocessing_assets(lock: dict, *, skip_agent: bool = True) -> dict[str, bytes]:
    existing = ROOT / 'packaging/preprocessing'
    if (existing / 'assets-manifest.json').is_file():
        manifest = json.loads((existing / 'assets-manifest.json').read_text('utf8'))
        assets = {}
        for name, expected in manifest['files'].items():
            if skip_agent and name.startswith('agent/'):
                continue
            path = (existing / name).resolve()
            if not path.is_relative_to(existing.resolve()):
                raise ValueError('Preprocessing asset escaped its directory.')
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != expected:
                raise ValueError('Preprocessing asset changed: ' + name)
            assets[name] = raw
    else:
        delivery = ROOT / '.local/runtime/solver-bundles' / lock['directory'] / 'delivery'
        raw = (delivery / 'manifest.json').read_bytes()
        if hashlib.sha256(raw).hexdigest() != lock['delivery_manifest_sha256']:
            raise ValueError('Published input reference does not match the source lock.')
        manifest = json.loads(raw)['files']
        assets = {}
        reference_files = {}
        for path in sorted((delivery / 'interface').rglob('*.json')):
            raw = path.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            if manifest[path.relative_to(delivery).as_posix()] != digest:
                raise ValueError('Published input reference changed.')
            relative = path.relative_to(delivery / 'interface').as_posix()
            assets['solver-reference/' + relative] = raw
            reference_files[relative] = digest
        assets['solver-reference/reference-manifest.json'] = json.dumps(dict(
            purpose='input_format_reference_only', source_delivery_manifest_sha256=lock['delivery_manifest_sha256'],
            solver=lock['solver'], files=reference_files), indent=2).encode()
        # Only published CPU readers are copied, never the numerical wheel.
        wheels = list((delivery / 'wheelhouse').glob('partitioned_mpm_solver-*.whl'))
        if len(wheels) != 1 or sha(wheels[0]) != manifest[wheels[0].relative_to(delivery).as_posix()]:
            raise ValueError('Published CPU reader source changed.')
        reader_files = {}
        with zipfile.ZipFile(wheels[0]) as wheel:
            for name in ('common.py', 'vtu_reader.py', 'result_reader.py'):
                relative = 'mpm_integration/' + name
                raw = wheel.read(relative)
                assets['result-reader/' + relative] = raw
                reader_files[relative] = hashlib.sha256(raw).hexdigest()
        assets['result-reader/mpm_integration/__init__.py'] = b'"""Published CPU result readers only; no numerical engine."""\n'
        assets['result-reader/reader.json'] = json.dumps(dict(format='particraft.result-reader/1',
            solver=lock['solver'], source_wheel_sha256=sha(wheels[0]), members=reader_files), indent=2).encode()
    assets['assets-manifest.json'] = json.dumps(dict(
        purpose='preprocessing_tools_and_public_input_reference_only', solver_included=False,
        files={name: hashlib.sha256(raw).hexdigest() for name, raw in assets.items()}), indent=2).encode()
    return assets


def export(output: Path) -> dict:
    if output.exists():
        raise FileExistsError('Use a new archive filename; existing deliveries are never overwritten.')
    if output.suffix.lower() != '.zip':
        raise ValueError('The development export must be a .zip file.')
    lock_path = ROOT / 'packaging/windows/mpm-runtime.lock.json'
    lock_bytes = lock_path.read_bytes()
    lock = json.loads(lock_bytes)
    assets = preprocessing_assets(lock)
    members = [(ROOT / n, n) for n in ROOT_FILES if (ROOT / n).is_file()]
    for name in SOURCE_DIRECTORIES:
        folder = ROOT / name
        if folder.is_dir() and not is_link(folder):
            members += [(p, p.relative_to(ROOT).as_posix()) for p in source_files(folder)
                        if source_path_allowed(p.relative_to(ROOT).as_posix())]
    secrets = local_secret_values()
    output.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary_name = tempfile.mkstemp(prefix=output.stem + '.partial-', suffix='.zip', dir=output.parent)
    os.close(handle)
    temporary = Path(temporary_name)
    records = []
    prefix = ROOT.name + '/'
    try:
        with zipfile.ZipFile(temporary, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as bundle:
            for path, relative in members:
                data = path.read_bytes()
                if any(secret in data for secret in secrets):
                    raise ValueError('Export stopped: a current local secret appears in source file ' + relative)
                bundle.writestr(prefix + relative, data)
                records.append({'path': relative, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()})
            generated = {'packaging/preprocessing/' + name: raw for name, raw in assets.items()}
            generated['particraft-development.json'] = json.dumps(dict(
                format='particraft.development/1', edition='preprocessing', solver_included=False,
                submission_available=False), indent=2).encode()
            for relative, raw in generated.items():
                if any(secret in raw for secret in secrets):
                    raise ValueError('Export stopped: a local secret appears in preprocessing asset ' + relative)
                bundle.writestr(prefix + relative, raw)
                records.append({'path': relative, 'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()})
            manifest = {
                'format': 'particraft.development-handoff/1', 'created_on': datetime.now().astimezone().date().isoformat(),
                'edition': 'preprocessing', 'solver_included': False, 'submission_available': False,
                'input_reference_solver': lock['solver'], 'prebuilt_agent_included': False,
                'independent_agent_included': True,
                'requires_bootstrap': True, 'installed_runtime_included': False,
                'personal_data_included': False, 'local_credentials_included': False,
                'excluded': sorted(GENERATED_DIRECTORIES | PRIVATE_NAMES),
                'files': sorted(records, key=lambda item: item['path']),
            }
            bundle.writestr(prefix + 'DEVELOPMENT-MANIFEST.json', json.dumps(manifest, ensure_ascii=False, indent=2))
        if lock_path.read_bytes() != lock_bytes:
            raise RuntimeError('The active source lock changed during export; retry from a consistent checkout.')
        with zipfile.ZipFile(temporary) as bundle:
            if len(bundle.namelist()) != len({name.casefold() for name in bundle.namelist()}):
                raise ValueError('Duplicate archive member.')
            bad = bundle.testzip()
            if bad:
                raise ValueError('Archive CRC check failed: ' + bad)
            for record in records:
                with bundle.open(prefix + record['path']) as stream:
                    if hashlib.file_digest(stream, 'sha256').hexdigest() != record['sha256']:
                        raise ValueError('Export hash mismatch: ' + record['path'])
        temporary.rename(output)
    finally:
        if temporary.exists():
            temporary.unlink()
    result = {'archive': str(output), 'bytes': output.stat().st_size,
              'sha256': sha(output), 'files': len(records), 'edition': 'preprocessing',
              'solver_included': False, 'submission_available': False,
              'crc_and_member_sha256_verified': True, 'current_secret_value_scan_passed': True,
              'personal_data_included': False, 'requires_bootstrap': True}
    output.with_suffix('.manifest.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), 'utf8')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(export(args.output.absolute()), ensure_ascii=False))
