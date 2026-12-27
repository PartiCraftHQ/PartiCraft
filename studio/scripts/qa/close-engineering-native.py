"""Normal shutdown of the exactly identified private QA runtime only."""
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'packages/solver-mcp/src'), str(ROOT / 'packages/solver-sdk/src')]
os.environ['PARTICRAFT_RUNTIME_ROOT'] = str(ROOT / '.local/tmp/i18qa/.local/runtime')
from tianix_solver_mcp import native_geometry as g

qa = json.loads((ROOT / 'artifacts/native-modeling-efficiency/engineering-foundation/qa-window.json').read_text(encoding='utf8'))
directory = Path(qa['directory'])
assert directory.is_relative_to(ROOT / '.local/tmp/i18qa/engineeringqa')
assert not g.process_alive(qa['owner']['pid']), 'Normally close the owned Electron window first.'
engine = g.task_result(directory)['engine']
assert engine['pid'] not in (37252, 44240)
assert Path(engine['active_directory']) == directory
assert Path(engine['runtime_base']).is_relative_to(ROOT / '.local/tmp/i18qa/.local/data')
started = time.monotonic()
if g.process_alive(engine['pid']):
    g.host(directory, dict(quit=True, visible=False))
while g.process_alive(engine['pid']) and time.monotonic() - started < 12:
    time.sleep(.1)
value = dict(private_native_pid=engine['pid'], runtime_id=engine['runtime_id'],
             normal_quit=True, exited=not g.process_alive(engine['pid']), seconds=time.monotonic()-started,
             original_user_processes_alive=all(g.process_alive(pid) for pid in (37252,44240)))
assert value['exited'] and value['original_user_processes_alive']
label = sys.argv[1] if len(sys.argv) > 1 else 'cleanup'
assert label.replace('-', '').isalnum()
(ROOT / 'artifacts/engineering-workspace' / (label+'.json')).write_text(json.dumps(value,indent=2),encoding='utf8')
print(json.dumps(value))
