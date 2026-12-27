"""Fetch the upstream profiler for development diagnostics, not the product."""
import hashlib
import io
import json
from pathlib import Path
import urllib.request
import zipfile

repo = Path(__file__).resolve().parents[2]
target = repo / '.local/tools/py-spy'
target.mkdir(parents=True, exist_ok=True)
meta = json.load(urllib.request.urlopen('https://pypi.org/pypi/py-spy/json', timeout=30))
wheel = next(item for item in meta['urls'] if item['filename'].endswith('win_amd64.whl'))
data = urllib.request.urlopen(wheel['url'], timeout=60).read()
digest = hashlib.sha256(data).hexdigest()
assert digest == wheel['digests']['sha256']
archive = zipfile.ZipFile(io.BytesIO(data))
entry = next(name for name in archive.namelist() if name.endswith('/py-spy.exe'))
(target / 'py-spy.exe').write_bytes(archive.read(entry))
for name in archive.namelist():
    if name.endswith('/LICENSE') or name.endswith('/LICENSE.txt'):
        (target / 'LICENSE').write_bytes(archive.read(name))
receipt = {'project':'https://github.com/benfred/py-spy','version':meta['info']['version'],
           'url':wheel['url'],'sha256':digest,'tool_path':str(target / 'py-spy.exe'),
           'purpose':'Read-only sampling of the owned current solver worker; no locals or credentials recorded'}
(repo / 'artifacts/example-grasp/profiler-source.json').write_text(json.dumps(receipt,indent=2),encoding='utf8')
print(json.dumps({'version':receipt['version'],'sha256':digest}))
