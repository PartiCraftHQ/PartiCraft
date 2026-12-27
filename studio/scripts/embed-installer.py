"""64-bit resource writer for large local Squirrel bundles.

Payload contract: Squirrel.Windows src/Update/Program.cs createSetupEmbeddedZip;
resource DATA/131/en-US: src/WriteZipToSetup/WriteZipToSetup.cpp.
The old 32-bit helper can exhaust its address space on the CUDA runtime payload.
"""
import ctypes as c
from ctypes import wintypes as w
import hashlib
import json
import mmap
from pathlib import Path
import sys
import zipfile
import argparse

assert sys.maxsize > 2**32, 'Embedding requires a 64-bit build interpreter'
root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser()
parser.add_argument('--preview', action='store_true')
args = parser.parse_args()
release = root / ('dist/preview/installer' if args.preview else 'dist/installer')
package = release / ('PartiCraftPreview-0.1.0-full.nupkg' if args.preview else 'Tianix-0.1.0-full.nupkg')
setup = release / ('PartiCraft-Preview-0.1.0-Setup.exe' if args.preview else 'Tianix-0.1.0-Setup.exe')
assert package.is_file() and setup.is_file()
payload = root / ('.local/installer-preview-input/bootstrap.zip' if args.preview else '.local/installer-input/bootstrap.zip')
payload.parent.mkdir(parents=True, exist_ok=True)
with zipfile.ZipFile(payload, 'w', compression=zipfile.ZIP_STORED) as archive:
    # The numerical runtime is already compressed inside the nupkg.
    for source, name in [(package,package.name), (release/'RELEASES','RELEASES'),
                         (root/'.local/installer-vendor/Squirrel.exe','Update.exe'),
                         (root/'assets/branding/setup.gif','background.gif'),
                         (root/'assets/branding/particraft.ico','setupIcon.ico')]:
        archive.write(source,name)

kernel = c.WinDLL('kernel32', use_last_error=True)
begin = kernel.BeginUpdateResourceW; begin.argtypes = [w.LPCWSTR,w.BOOL]; begin.restype = w.HANDLE
update = kernel.UpdateResourceW; update.argtypes = [w.HANDLE,w.LPCWSTR,c.c_void_p,w.WORD,c.c_void_p,w.DWORD]; update.restype = w.BOOL
end = kernel.EndUpdateResourceW; end.argtypes = [w.HANDLE,w.BOOL]; end.restype = w.BOOL
handle = begin(str(setup), False)
if not handle: raise c.WinError(c.get_last_error())
committed = False
try:
    with payload.open('r+b') as file, mmap.mmap(file.fileno(),0,access=mmap.ACCESS_COPY) as mapped:
        buffer = (c.c_char * len(mapped)).from_buffer(mapped)
        try:
            if not update(handle,'DATA',c.c_void_p(131),0x0409,c.addressof(buffer),len(mapped)):
                raise c.WinError(c.get_last_error())
            if not end(handle,False): raise c.WinError(c.get_last_error())
            committed = True
        finally: del buffer
finally:
    if not committed: end(handle,True)

# Verify the actual PE resource, not merely a successful helper exit code.
load = kernel.LoadLibraryExW; load.argtypes=[w.LPCWSTR,w.HANDLE,w.DWORD]; load.restype=w.HMODULE
find = kernel.FindResourceExW; find.argtypes=[w.HMODULE,w.LPCWSTR,c.c_void_p,w.WORD]; find.restype=w.HRSRC
size = kernel.SizeofResource; size.argtypes=[w.HMODULE,w.HRSRC]; size.restype=w.DWORD
free = kernel.FreeLibrary; free.argtypes=[w.HMODULE]; free.restype=w.BOOL
module = load(str(setup),None,2)
if not module: raise c.WinError(c.get_last_error())
try:
    resource = find(module,'DATA',c.c_void_p(131),0x0409)
    embedded_size = size(module,resource)
    assert embedded_size == payload.stat().st_size, 'Installer payload was not embedded completely'
    load_resource = kernel.LoadResource
    load_resource.argtypes = [w.HMODULE, w.HRSRC]; load_resource.restype = w.HGLOBAL
    lock_resource = kernel.LockResource
    lock_resource.argtypes = [w.HGLOBAL]; lock_resource.restype = c.c_void_p
    pointer = lock_resource(load_resource(module, resource))
    if not pointer: raise c.WinError(c.get_last_error())
    embedded_hash = hashlib.sha256()
    for offset in range(0, embedded_size, 1024*1024):
        embedded_hash.update(c.string_at(pointer+offset, min(1024*1024, embedded_size-offset)))
    with payload.open('rb') as stream:
        expected_hash = hashlib.file_digest(stream, 'sha256').hexdigest()
    assert embedded_hash.hexdigest() == expected_hash, 'Embedded installer payload differs from archive'
finally: free(module)
report = {'setup': setup.name, 'embedded_bytes': embedded_size,
          'payload_sha256': expected_hash, 'verified': True}
audit = root / ('dist/preview/installer-integrity.json' if args.preview else 'artifacts/release/installer-integrity.json')
audit.parent.mkdir(parents=True, exist_ok=True)
audit.write_text(json.dumps(report, indent=2), encoding='utf8')
print(json.dumps(report), flush=True)
