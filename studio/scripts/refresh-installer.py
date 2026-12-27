"""Refresh an existing unsigned installer after rebuilding the portable folder.

Reuse compressed, unchanged runtime files. Compare every payload path/size/CRC,
update a temporary archive with the pinned 7-Zip, test it, then publish it. A
version or branding change still requires the full make-installer.cjs command.
"""
from pathlib import Path
import hashlib
import json
import os
import shutil
import subprocess
import time
import zipfile
import zlib
import argparse

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser()
parser.add_argument('--preview', action='store_true')
args = parser.parse_args()
package = root / ('dist/preview/PartiCraft-Preview-win32-x64' if args.preview else 'dist/PartiCraft-win32-x64')
release = root / ('dist/preview/installer' if args.preview else 'dist/installer')
version = json.loads((root/'apps/studio/package.json').read_text(encoding='utf8'))['version']
archive = release / (f'PartiCraftPreview-{version}-full.nupkg' if args.preview else f'Tianix-{version}-full.nupkg')
assert archive.is_file(), 'Make a full installer first'
seven_zip = root / '.local/installer-vendor/7z-x64.exe'
stage = root / '.local/installer-refresh' / str(time.time_ns())
stage.mkdir(parents=True)
temporary = stage / archive.name
prefix = 'lib/net45/'

def fingerprint(path):
    crc = 0
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024*1024), b''):
            crc = zlib.crc32(block, crc)
    return path.stat().st_size, crc & 0xffffffff

def inventory(path):
    with zipfile.ZipFile(path) as bundle:
        names = [item.filename for item in bundle.infolist() if not item.is_dir()]
        assert len(names) == len(set(names)), 'Duplicate ZIP entries'
        return {item.filename: (item.file_size, item.CRC) for item in bundle.infolist()
                if not item.is_dir() and item.filename.startswith(prefix)}

expected = {prefix + file.relative_to(package).as_posix(): fingerprint(file)
            for file in package.rglob('*') if file.is_file()}
assert expected and prefix+'PartiCraft.exe' in expected
previous = inventory(archive)
changed = [name for name, value in expected.items() if previous.get(name) != value]
removed = sorted(previous.keys() - expected.keys())
for name in [*changed, *removed]:
    assert name.startswith(prefix) and '..' not in Path(name).parts

shutil.copyfile(archive, temporary)
for name in changed:
    destination = stage/name
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(package/name[len(prefix):], destination)

def update_zip(command, names):
    if not names: return
    listing = stage/f'{command}.txt'
    listing.write_text('\n'.join(names)+'\n', encoding='utf8')
    subprocess.run([str(seven_zip), command, str(temporary), '@'+str(listing),
                    '-tzip', '-mx=5', '-mcu=on', '-scsUTF-8', '-y'], cwd=stage, check=True,
                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                   stdout=subprocess.DEVNULL)

update_zip('d', removed)
update_zip('a', changed)
assert inventory(temporary) == expected, 'Updated installer does not match portable payload'
subprocess.run([str(seven_zip), 't', str(temporary)], check=True,
               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
               stdout=subprocess.DEVNULL)
sha1 = hashlib.sha1()
with temporary.open('rb') as stream:
    for block in iter(lambda: stream.read(1024*1024), b''): sha1.update(block)
size = temporary.stat().st_size
os.replace(temporary, archive)
(release/'RELEASES').write_text(f'{sha1.hexdigest().upper()} {archive.name} {size}\n', encoding='utf8')
report = dict(payload_files=len(expected), changed=len(changed), removed=len(removed),
              zip_test=True, portable_matches_installer=True)
(root/'artifacts/release').mkdir(parents=True, exist_ok=True)
(root / ('dist/preview/payload-audit.json' if args.preview else 'artifacts/release/payload-audit.json')).write_text(json.dumps(report, indent=2), encoding='utf8')
print(json.dumps(report), flush=True)
subprocess.run([str(root/'.local/runtime/python/python.exe'), '-I',
                str(root/'scripts/embed-installer.py'), *(['--preview'] if args.preview else [])], check=True,
               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
