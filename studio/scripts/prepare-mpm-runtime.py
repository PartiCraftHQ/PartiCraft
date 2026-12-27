"""Stage and install the locked external MPM delivery without pip or examples."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def verify_delivery(directory: Path, lock: dict) -> dict:
    if digest(directory / 'manifest.json') != lock['delivery_manifest_sha256']:
        raise ValueError('Delivery manifest differs from the pinned SHA256.')
    manifest = json.loads((directory / 'manifest.json').read_text(encoding='utf8'))
    if manifest['solver'] != lock['solver'] or manifest['delivery_revision'] != lock['delivery_revision']:
        raise ValueError('Delivery identity differs from the MPM runtime lock.')
    expected = set(manifest['files']) | {'manifest.json'}
    actual = {p.relative_to(directory).as_posix() for p in directory.rglob('*') if p.is_file()}
    if expected != actual:
        raise ValueError('Delivery file set differs from its immutable manifest.')
    for name, sha256 in manifest['files'].items():
        relative = PurePosixPath(name)
        if relative.is_absolute() or '..' in relative.parts or ':' in name or '\\' in name:
            raise ValueError('Unsafe delivery member: ' + name)
        if digest(directory / name) != sha256:
            raise ValueError('Delivery hash mismatch: ' + name)
    return manifest


def stage(runtime: Path, source: Path, lock: dict) -> Path:
    verify_delivery(source, lock)
    bundle = runtime / 'solver-bundles' / lock['directory']
    delivery = bundle / 'delivery'
    if delivery.exists():
        verify_delivery(delivery, lock)
        if digest(delivery / 'manifest.json') != digest(source / 'manifest.json'):
            raise ValueError('Existing staged delivery differs; inspect before replacing it.')
    else:
        bundle.mkdir(parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix='delivery.stage-', dir=bundle))
        try:
            shutil.copytree(source, temporary, dirs_exist_ok=True)
            verify_delivery(temporary, lock)
            temporary.rename(delivery)
        finally:
            if temporary.exists() and temporary.parent.resolve() == bundle.resolve():
                shutil.rmtree(temporary)
    shutil.copy2(ROOT / 'packaging/windows/mpm-launcher.py', runtime / 'mpm-launcher.py')
    shutil.copy2(ROOT / 'packaging/windows/mpm-runtime.lock.json', runtime / 'mpm-runtime.lock.json')
    # Remove arbitrary development budgets, not physical GPU/memory boundaries.
    # Keep single-GPU concurrency and upstream transport/queue safeguards.
    (bundle / 'service-limits.json').write_text(json.dumps({
        'max_grid_cells': 1_000_000_000_000,
        'max_estimated_particles': 1_000_000_000_000,
        'concurrency': 1,
        'wall_time_seconds': 2_147_483_647,
    }, indent=2) + '\n', encoding='utf8')
    return delivery


def extract_delivery(archive_path: Path, destination: Path, lock: dict) -> Path:
    if digest(archive_path) != lock['archive_sha256']:
        raise ValueError('Integration ZIP differs from the pinned SHA256.')
    if destination.exists():
        verify_delivery(destination, lock)
        return destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix='mpm.delivery-', dir=destination.parent))
    try:
        prefix = lock['delivery_directory']
        with zipfile.ZipFile(archive_path) as archive:
            for member in archive.infolist():
                path = PurePosixPath(member.filename)
                if (path.is_absolute() or '..' in path.parts or ':' in member.filename
                        or '\\' in member.filename or not path.parts or path.parts[0] != prefix
                        or (member.external_attr >> 16) & 0o170000 == 0o120000):
                    raise ValueError('Unsafe integration ZIP member: ' + member.filename)
                archive.extract(member, temporary)
        extracted = temporary / prefix
        verify_delivery(extracted, lock)
        extracted.rename(destination)
    finally:
        if temporary.exists() and temporary.parent.resolve() == destination.parent.resolve():
            shutil.rmtree(temporary)
    return destination


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--delivery', type=Path)
    parser.add_argument('--archive', type=Path, help='Read-only integration ZIP; SHA256 checked before safe extraction.')
    parser.add_argument('--runtime', type=Path, default=ROOT / '.local/runtime')
    parser.add_argument('--doctor', action='store_true', help='Run the upstream real FP64 GPU readiness probe (no simulation).')
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    lock = json.loads((ROOT / 'packaging/windows/mpm-runtime.lock.json').read_text(encoding='utf8'))
    if args.report is None:
        args.report = ROOT / 'artifacts' / lock['directory'] / 'deployment.json'
    runtime = args.runtime.resolve()
    source = (args.delivery or ROOT / '.local/integrations' / lock['delivery_directory']).resolve()
    if args.archive:
        if args.delivery:
            parser.error('Use either --delivery or --archive.')
        source = extract_delivery(args.archive.resolve(), source, lock)
    if not source.is_dir() and not args.delivery:
        source = runtime / 'solver-bundles' / lock['directory'] / 'delivery'
    if not (runtime / 'python/python.exe').is_file():
        parser.error('Prepare the product-managed CPython 3.13 runtime first.')
    stage(runtime, source, lock)
    python = runtime / 'python/python.exe'
    launcher = runtime / 'mpm-launcher.py'
    report = {'solver': lock['solver'], 'source': str(source), 'runtime': str(runtime), 'examples_executed': False}
    operations = [('installation', ['--prepare-installation']), ('inventory', ['inventory'])]
    if args.doctor:
        operations.append(('doctor', ['cli', 'doctor', '--timeout', '40']))
    for operation, command in operations:
        result = subprocess.run([str(python), '-I', '-X', 'utf8', str(launcher), *command],
                                capture_output=True, text=True, encoding='utf8', timeout=240)
        try:
            payload = json.loads(result.stdout)
        except ValueError:
            payload = {'stdout': result.stdout}
        report[operation] = {'returncode': result.returncode, 'result': payload, 'stderr': result.stderr}
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
        if result.returncode:
            raise RuntimeError(f'MPM {operation} failed; see {args.report}: {result.stderr}')
    print(json.dumps({'passed': True, 'report': str(args.report), 'solver': lock['solver']}, ensure_ascii=False))


if __name__ == '__main__':
    main()
