"""Normally stop only the identified saved QA native runtime after app exit."""
import json
import os
from pathlib import Path
import sys
import time
import hashlib
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'packages/solver-mcp/src'), str(ROOT / 'packages/solver-sdk/src')]
os.environ['PARTICRAFT_RUNTIME_ROOT'] = str(ROOT / '.local/tmp/i18qa/.local/runtime')
from tianix_solver_mcp import native_geometry as g
ART = ROOT / 'artifacts/mpm-2.0.0/native-view'
qa = json.loads((ROOT / 'artifacts/native-modeling-efficiency/mpm2-dam-live/qa-window.json').read_text(encoding='utf8'))
directory = Path(qa['directory'])
assert directory.is_relative_to(ROOT / '.local/tmp/i18qa/mpmqa')
assert not g.process_alive(53192), 'The already requested Electron normal close must finish first.'
engine = g.task_result(directory)['engine']
assert engine['pid'] == 28100 and Path(engine['active_directory']) == directory
assert Path(engine['runtime_base']).is_relative_to(ROOT / '.local/tmp/i18qa/.local/data')
models = []
def files():
    out = []
    for path in (directory / 'models').glob('*.FCStd'):
        with ZipFile(path) as archive:
            out.append(dict(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                breps={name: hashlib.sha256(archive.read(name)).hexdigest() for name in archive.namelist() if name.lower().endswith('.brp')},
                gui_xml=archive.read('GuiDocument.xml').decode('utf8')))
    return out
before = files()
started = time.monotonic()
if g.process_alive(engine['pid']): g.host(directory, dict(quit=True, visible=False))
while g.process_alive(engine['pid']) and time.monotonic() - started < 12: time.sleep(.1)
after = files()
assert [item['breps'] for item in before] == [item['breps'] for item in after]
output = dict(electron_normal_close=True, electron_alive=False, private_native_pid=engine['pid'],
    native_normal_quit_requested=True, native_exited=not g.process_alive(engine['pid']), native_quit_seconds=time.monotonic() - started,
    geometry_breps_unchanged=True, before_models=before, after_models=after,
    note='Private shared native runtime remained after the last Electron owner closed; explicit normal host quit saved and closed only this QA runtime. No force termination or user-instance operation.')
(ART / 'cleanup.json').write_text(json.dumps(output,ensure_ascii=False,indent=2),encoding='utf8')
print(json.dumps({k:v for k,v in output.items() if k not in ('before_models','after_models')},ensure_ascii=False))
