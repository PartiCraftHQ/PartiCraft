"""Inventory a no-engine package and compare installer payload with its source."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import zipfile
import zlib

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser()
parser.add_argument('--installer', action='store_true')
args = parser.parse_args()
package = root / 'dist/preview/PartiCraft-Preview-win32-x64'
runtime = package / 'resources/runtime'
asset_spec = importlib.util.spec_from_file_location('portable_runtime_assets', root / 'scripts/portable_runtime_assets.py')
runtime_assets = importlib.util.module_from_spec(asset_spec)
asset_spec.loader.exec_module(runtime_assets)
edition = json.loads((runtime / 'particraft-distribution.json').read_text(encoding='utf8'))
assert edition['edition'] == 'preprocessing' and not edition['submission_available']
independent_cad = 'precision_cad' in edition['included']
independent_agent = 'particraft_agent' in edition['included']
native_members = [] if independent_cad else runtime_assets.verify_native_runtime(runtime / 'studio', root / 'apps/studio/runtime')
for relative in ('solvers', 'solver-bundles', 'cuda', 'mpm-launcher.py',
                 'python/Lib/site-packages/mpm', 'python/Lib/site-packages/cupy', 'agent/staging'):
    assert not (runtime / relative).exists(), 'Unexpected engine/cache: ' + relative
site = 'python/Lib/site-packages/'
required = ['python/python.exe', 'python/Lib/gmsh-4.15.dll',
            site + 'particraft_preprocessing/__init__.py', site + 'tianix_solver_sdk/distribution.py']
assert independent_cad, 'Independent precision_cad runtime is required'
for path in runtime.rglob('*'):
    assert path.suffix.lower() != '.fcmacro', 'Legacy CAD startup macro: ' + str(path)
required += [site + 'particraft_cad/__main__.py', site + 'OCP/__init__.py']
assert independent_agent, 'Independent Python Agent (particraft_agent) is required; legacy Rust agent has been retired'
assert not (runtime / 'agent').exists(), 'The legacy Agent executable directory is unexpectedly included'
required += [site + 'particraft_agent/__main__.py', site + 'websockets/__init__.py']
for relative in required:
    assert (runtime / relative).is_file(), 'Missing preprocessing component: ' + relative
files = [path for path in package.rglob('*') if path.is_file()]
for path in files:
    assert path.name.lower() not in ('.env', 'credentials.env', 'sessions.db', 'sessions.db-wal', 'sessions.db-shm'), 'Private data in payload'

report = dict(edition='preprocessing', engine_included=False, cuda_included=False,
              file_count=len(files), uncompressed_bytes=sum(p.stat().st_size for p in files), private_file_check=True,
              native_bridge_modules=native_members, independent_cad=independent_cad,
              independent_agent=independent_agent)
critical = [package / 'PartiCraft.exe', package / 'resources/app.asar', *(runtime / p for p in required)]
report['critical'] = [dict(file=p.relative_to(package).as_posix(), bytes=p.stat().st_size,
                          sha256=hashlib.file_digest(p.open('rb'), 'sha256').hexdigest()) for p in critical]
if args.installer:
    release = root / 'dist/preview/installer'
    archive = release / 'PartiCraftPreview-0.1.0-full.nupkg'
    setup = release / 'PartiCraft-Preview-0.1.0-Setup.exe'
    def fingerprint(file):
        crc = 0
        with file.open('rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                crc = zlib.crc32(block, crc)
        return file.stat().st_size, crc & 0xffffffff
    expected = {p.relative_to(package).as_posix().lower(): fingerprint(p) for p in files}
    with zipfile.ZipFile(archive) as bundle:
        actual = {p.filename[len('lib/net45/'):].lower(): (p.file_size, p.CRC) for p in bundle.infolist()
                  if not p.is_dir() and p.filename.startswith('lib/net45/')}
        assert actual == expected, 'Installer payload differs from verified package'
        assert bundle.testzip() is None, 'Installer archive CRC failure'
    report.update(installer_matches_package=True, installer_archive_crc=True,
                  installer=dict(file=setup.name, bytes=setup.stat().st_size,
                                 sha256=hashlib.file_digest(setup.open('rb'), 'sha256').hexdigest()))
(root / 'dist/preview/manifest.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
print(json.dumps({k: v for k, v in report.items() if k != 'critical'}, ensure_ascii=False), flush=True)
