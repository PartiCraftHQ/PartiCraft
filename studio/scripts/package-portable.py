"""Create a clean, self-contained Windows acceptance ZIP with matching source."""
from __future__ import annotations
import argparse
from datetime import datetime
import hashlib
import importlib.util
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('source_export', ROOT / 'scripts/export-development.py')
exporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exporter)
asset_spec = importlib.util.spec_from_file_location('portable_runtime_assets', ROOT / 'scripts/portable_runtime_assets.py')
runtime_assets = importlib.util.module_from_spec(asset_spec)
asset_spec.loader.exec_module(runtime_assets)


def record(path: Path, root: Path) -> dict:
    return dict(path=path.relative_to(root).as_posix(), bytes=path.stat().st_size, sha256=exporter.sha(path))


def validate_paths(names: list[str]) -> None:
    seen = set()
    for name in names:
        path = PurePosixPath(name)
        raw_parts = name.split('/')
        if (not name or path.is_absolute() or any(part in {'', '.', '..'} for part in raw_parts)
                or '\\' in name or ':' in name or any(ord(char) < 32 for char in name)
                or any(char in name for char in '<>"|?*')):
            raise ValueError('Unsafe delivery path: ' + name)
        key = name.casefold()
        if key in seen or any(part.endswith((' ', '.')) for part in path.parts):
            raise ValueError('Conflicting Windows delivery path: ' + name)
        if any(re.fullmatch(r'(con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\..*)?', part, re.I)
               for part in path.parts):
            raise ValueError('Reserved Windows delivery path: ' + name)
        seen.add(key)
    for name in seen:
        if any(parent.as_posix() in seen for parent in PurePosixPath(name).parents if parent.as_posix() != '.'):
            raise ValueError('File/directory conflict: ' + name)


def scan_secrets(path: Path, secrets: set[bytes]) -> None:
    secrets = {value for value in secrets if value}
    if not secrets:
        return
    overlap = max(map(len, secrets)) - 1
    tail = b''
    with path.open('rb') as reader:
        while data := reader.read(1024 * 1024):
            block = tail + data
            if any(value in block for value in secrets):
                raise ValueError('Credential content found in delivery file: ' + path.name)
            tail = block[-overlap:] if overlap else b''


def copy_source(destination: Path) -> None:
    members = [(ROOT / name, name) for name in exporter.ROOT_FILES if (ROOT / name).is_file()]
    for name in exporter.SOURCE_DIRECTORIES:
        folder = ROOT / name
        if folder.is_dir() and not exporter.is_link(folder):
            members += [(p, p.relative_to(ROOT).as_posix()) for p in exporter.source_files(folder)
                        if exporter.source_path_allowed(p.relative_to(ROOT).as_posix())]
    for source, name in members:
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    lock = json.loads((ROOT / 'packaging/windows/mpm-runtime.lock.json').read_text('utf8'))
    for name, raw in exporter.preprocessing_assets(lock).items():
        target = destination / 'packaging/preprocessing' / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    shutil.copy2(ROOT / 'particraft-development.json', destination / 'particraft-development.json')
    files = [record(p, destination) for p in sorted(destination.rglob('*')) if p.is_file()]
    manifest = dict(format='particraft.development-handoff/1', created_on=datetime.now().astimezone().date().isoformat(),
                    edition='preprocessing', solver_included=False, submission_available=False,
                    requires_bootstrap=True, prebuilt_agent_included=False, independent_agent_included=True, files=files)
    (destination / 'DEVELOPMENT-MANIFEST.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), 'utf8')


def _package_staged(app: Path, output: Path, archive: Path, version: str, secrets: set[bytes],
                    *, include_source: bool = True) -> dict:
    app, output, archive = app.resolve(), output.absolute(), archive.absolute()
    if output.exists() or archive.exists():
        raise FileExistsError('Delivery directory/archive already exists; inspect it instead of overwriting')
    if not (app / 'PartiCraft.exe').is_file() or not (app / 'resources/app.asar').is_file():
        raise ValueError('A compiled Electron application is required')
    distribution = json.loads((app / 'resources/runtime/particraft-distribution.json').read_text('utf8'))
    if distribution.get('edition') != 'preprocessing':
        raise ValueError('Only the verified preprocessing edition may be distributed')
    runtime_assets.verify_native_runtime(app / 'resources/runtime/studio', ROOT / 'apps/studio/runtime')
    output.mkdir(parents=True)
    for source in app.rglob('*'):
        if exporter.is_link(source):
            raise ValueError('Link in compiled application: ' + source.relative_to(app).as_posix())
        if not source.is_file():
            continue
        name = source.relative_to(app).as_posix()
        # The local help page is runtime documentation; engineering plans and
        # historical reports belong only to the filtered maintenance source.
        if name.startswith('resources/docs/') and name != 'resources/docs/help.html':
            continue
        if name.startswith('resources/runtime/') and source.suffix.casefold() == '.pdb':
            continue
        if any(part.casefold() in {'.local', 'artifacts', '__pycache__', '.pytest_cache', 'test-results', 'playwright-report', 'coverage'}
               or part.casefold().startswith('pytest-cache-') for part in PurePosixPath(name).parts):
            raise ValueError('Generated state in application: ' + name)
        lowered = source.name.casefold()
        if (lowered in {name.casefold() for name in exporter.PRIVATE_NAMES}
                or lowered.startswith('.env') and lowered != '.env.example'
                or lowered.endswith(('.pyc', '.pyo', '.log', '.secrets.env'))):
            raise ValueError('Private or temporary file in application: ' + name)
        target = output / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    shutil.copy2(ROOT / '版本交付说明.md', output / '版本交付说明.md')
    if include_source:
        copy_source(output / 'source')
        shutil.copy2(ROOT / 'BUG修复准则.md', output / 'BUG修复准则.md')
        (output / 'AGENTS.md').write_text('# PartiCraft 便携验收交付\n\n先读 [BUG修复准则.md](BUG修复准则.md) 和 [版本交付说明.md](版本交付说明.md)。\n\n双击根目录 PartiCraft.exe 验收，无需初始化。维护源码位于 source/；修改前遵守 source/AGENTS.md。\n', 'utf8')
    records = [record(p, output) for p in sorted(output.rglob('*')) if p.is_file()]
    validate_paths([r['path'] for r in records])
    for item in records:
        scan_secrets(output / item['path'], secrets)
    manifest = dict(format='particraft.portable-release/1', product='PartiCraft', version=version,
                    created_on=datetime.now().astimezone().date().isoformat(), edition='preprocessing',
                    requires_bootstrap=False, runtime_included=True, solver_included=False,
                    maintenance_source_included=include_source, files=records)
    (output / 'RELEASE-MANIFEST.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), 'utf8')
    archive.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED, compresslevel=5) as bundle:
        for path in sorted(output.rglob('*')):
            if path.is_file():
                bundle.write(path, output.name + '/' + path.relative_to(output).as_posix())
    with zipfile.ZipFile(archive) as bundle:
        validate_paths(bundle.namelist())
        if bad := bundle.testzip():
            raise ValueError('ZIP CRC failure: ' + bad)
        for item in records:
            with bundle.open(output.name + '/' + item['path']) as reader:
                if hashlib.file_digest(reader, 'sha256').hexdigest() != item['sha256']:
                    raise ValueError('ZIP member hash mismatch: ' + item['path'])
    digest = exporter.sha(archive)
    archive.with_suffix(archive.suffix + '.sha256').write_text(digest + '  ' + archive.name + '\n', 'ascii')
    return dict(archive=str(archive), bytes=archive.stat().st_size, files=len(records), sha256=digest,
                requires_bootstrap=False, content_verified=True)


def package(app: Path, output: Path, archive: Path, version: str, secrets: set[bytes],
            *, include_source: bool = True) -> dict:
    app, output, archive = app.resolve(), output.resolve(), archive.resolve()
    checksum = archive.with_suffix(archive.suffix + '.sha256')
    if output.exists() or archive.exists() or checksum.exists():
        raise FileExistsError('Delivery directory/archive/checksum already exists; never overwrite a delivery')
    if (output.is_relative_to(app) or app.is_relative_to(output)
            or archive.is_relative_to(output) or archive.is_relative_to(app)
            or output.is_relative_to(ROOT.resolve())):
        raise ValueError('Delivery paths must be outside the source/application tree and archive outside delivery')
    if archive.suffix.casefold() != '.zip' or not version.strip():
        raise ValueError('A .zip archive and explicit version are required')
    validate_paths([output.name, archive.name])
    output.parent.mkdir(parents=True, exist_ok=True)
    archive.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix='.particraft-release-', dir=output.parent)).resolve()
    if temporary.parent != output.parent or not temporary.name.startswith('.particraft-release-'):
        raise ValueError('Unexpected release staging path')
    archive_temporary = Path(tempfile.mkdtemp(prefix='.particraft-archive-', dir=archive.parent)).resolve()
    if archive_temporary.parent != archive.parent or not archive_temporary.name.startswith('.particraft-archive-'):
        raise ValueError('Unexpected archive staging path')
    try:
        staged_output = temporary / output.name
        staged_archive = archive_temporary / archive.name
        result = _package_staged(app, staged_output, staged_archive, version, secrets,
                                 include_source=include_source)
        if output.exists() or archive.exists() or checksum.exists():
            raise FileExistsError('A delivery appeared during packaging; no existing files were replaced')
        staged_output.rename(output)
        try:
            staged_archive.rename(archive)
            staged_archive.with_suffix(staged_archive.suffix + '.sha256').rename(checksum)
        except Exception:
            # Keep the staged directory recoverable instead of leaving a final
            # version that was never fully published.
            output.rename(staged_output)
            if archive.is_file() and exporter.sha(archive) == result['sha256']:
                archive.rename(staged_archive)
            raise
        return {**result, 'archive': str(archive)}
    finally:
        # This path was created by mkdtemp and checked to be a direct child of
        # the requested delivery parent, never a source or existing version.
        if temporary.parent == output.parent and temporary.name.startswith('.particraft-release-'):
            shutil.rmtree(temporary)
        if archive_temporary.parent == archive.parent and archive_temporary.name.startswith('.particraft-archive-'):
            shutil.rmtree(archive_temporary)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--version', required=True)
    parser.add_argument('--secret-file', type=Path)
    parser.add_argument('--runtime-only', action='store_true',
                        help='Put the application and recipient instructions in the ZIP; export maintenance source separately.')
    args = parser.parse_args()
    secrets = exporter.local_secret_values()
    if args.secret_file:
        for line in args.secret_file.read_text('utf8').splitlines():
            if '=' in line and len(value := line.split('=', 1)[1].strip().strip('\"\'')) >= 12:
                secrets.add(value.encode('utf8'))
    print(json.dumps(package(args.app, args.output, args.archive, args.version, secrets,
                             include_source=not args.runtime_only), ensure_ascii=False))
