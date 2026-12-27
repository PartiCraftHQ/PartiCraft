"""Developer QA snapshots of completed output files, never a result manifest.

Only this project's already authenticated current local job is eligible. The
snapshots remain explicitly partial; final delivery must use the public API.
No solver implementation or private numerical API is imported.
"""
import hashlib
import json
from pathlib import Path
import shutil
import sys
import numpy as np

repo = Path(__file__).resolve().parents[2]
w = json.loads((repo / 'artifacts/example-grasp/workspace.json').read_text(encoding='utf8'))
root = Path(w['workspace']['path']).resolve()
state = json.loads((root / '.solver-integration/state.json').read_text(encoding='utf8'))
job_id = state['job_id']
assert job_id == 'job-a4f9955db7ab424e9cf01a378288ae45'
source_root = (repo / '.local/data/solver-mpm-2.0.0/service/jobs' / job_id / 'output').resolve()
assert source_root.is_relative_to((repo / '.local/data/solver-mpm-2.0.0/service/jobs').resolve())
target = root / 'results/阶段诊断'
target.mkdir(parents=True, exist_ok=True)
items = []

def stable_bytes(path):
    a = path.stat()
    data = path.read_bytes()
    b = path.stat()
    assert (a.st_size, a.st_mtime_ns) == (b.st_size, b.st_mtime_ns), 'File changed during diagnostic snapshot'
    return data

# Use closed, earlier files rather than the latest file a writer may own.
candidates = sorted(source_root.glob('*.npz'), key=lambda p:p.stat().st_mtime_ns)
assert len(candidates) >= 3
for source in (candidates[0], candidates[-2]):
    data = stable_bytes(source)
    destination = target / source.name
    destination.write_bytes(data)
    with np.load(destination, allow_pickle=False) as frame:
        t = float(frame['time'])
        stress = frame['stress']
        vm = np.sqrt(.5*((stress[:,0]-stress[:,1])**2+(stress[:,1]-stress[:,2])**2+(stress[:,2]-stress[:,0])**2)+3*np.sum(stress[:,3:]**2,axis=1))
        item = {'path':str(destination),'source':str(source),'sha256':hashlib.sha256(data).hexdigest(),'time_s':t,
                'particle_count':len(frame['x']),'mass_kg':float(frame['mass'].sum()),'volume_m3':float(frame['volume'].sum()),
                'max_von_mises_Pa':float(vm.max()),'p99_von_mises_Pa':float(np.percentile(vm,99)),
                'body_names':frame['body_names'].tolist(),'body_center_m':frame['body_center'].tolist()}
        items.append(item)
scene = source_root / 'geometry_scene.json'
data = stable_bytes(scene)
(target / scene.name).write_bytes(data)
items.append({'path':str(target / scene.name),'source':str(scene),'sha256':hashlib.sha256(data).hexdigest()})
# CSV is append-only. Take the already present prefix and retain complete rows.
history = source_root / 'history.csv'
with history.open('rb') as stream:
    data = stream.read(history.stat().st_size)
data = data[:data.rfind(b'\n')+1]
assert data
(target / 'history-partial.csv').write_bytes(data)
items.append({'path':str(target / 'history-partial.csv'),'source':str(history),'sha256':hashlib.sha256(data).hexdigest(),'complete_lines':data.count(b'\n')})
report = {'schema':'particraft-development-snapshot/v1','job_id':job_id,'complete':False,
          'purpose':'实际进行中工况的阶段诊断，不是公开ResultManifest，不用于最终抓握结论','items':items}
(target / '诊断来源.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
(repo / 'artifacts/example-grasp/partial-diagnostics.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
print(json.dumps({'complete':False,'frames':items[:2],'partial_csv_rows':data.count(b'\n')-1},ensure_ascii=False))
