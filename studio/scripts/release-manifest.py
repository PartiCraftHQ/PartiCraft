"""Legacy full-solver release manifest; preprocessing uses scripts/package-portable.py."""

from pathlib import Path
import hashlib
import json
import time

root = Path(__file__).resolve().parents[1]
product_version = json.loads((root / 'package.json').read_text(encoding='utf-8-sig'))['version']
package = root / 'dist/PartiCraft-win32-x64'
assert (package / 'PartiCraft.exe').is_file()
runtime = package / 'resources/runtime'
lock = json.loads((runtime / 'mpm-runtime.lock.json').read_text(encoding='utf8'))
delivery = runtime / 'solver-bundles' / lock['directory'] / 'delivery'
assert not (runtime / 'python/Lib/site-packages/mpm').exists(), 'Retired shared MPM engine in release'
assert not (runtime / 'solvers').exists(), 'Development absolute-path MPM installation in release'
assert hashlib.sha256((delivery / 'manifest.json').read_bytes()).hexdigest() == lock['delivery_manifest_sha256']
for name, sha256 in json.loads((delivery / 'manifest.json').read_text(encoding='utf8'))['files'].items():
    assert hashlib.sha256((delivery / name).read_bytes()).hexdigest() == sha256, f'MPM delivery changed: {name}'
for forbidden in ('credentials.env', 'sessions.db', 'settings.json', '.env', 'state.json'):
    assert not list(package.rglob(forbidden)), f'Private data found in package: {forbidden}'
critical = [package / 'PartiCraft.exe', package / 'resources/app.asar',
            package / 'resources/runtime/python/Lib/site-packages/particraft_agent/__main__.py',
            package / 'resources/runtime/python/python.exe', runtime / 'mpm-launcher.py',
            runtime / 'mpm-runtime.lock.json', delivery / 'manifest.json',
            runtime / 'solver-bundles' / lock['directory'] / 'service-limits.json']
critical += list((root / 'dist/installer').glob('*.exe'))
records = []
for p in critical:
    h = hashlib.sha256()
    with p.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''): h.update(block)
    records.append(dict(file=p.relative_to(root / 'dist').as_posix(), bytes=p.stat().st_size, sha256=h.hexdigest()))
report = dict(product='PartiCraft', version=product_version, date=time.strftime('%Y-%m-%d'),
              electron='42.3.3', python='3.13.5', cuda='12.9', solver=lock['solver'], signed=False, files=records)
(root / 'dist/manifest.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
print(json.dumps({'package_files':len(list(package.rglob('*'))), 'checked_binaries':len(records), 'private_data_check':True}))
