"""Read this project's actual jobs only through the public solver SDK."""
import json
import os
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / 'packages/solver-sdk/src'))
from tianix_solver_sdk.integration import SolverIntegrationClient, SolverIntegrationError

w = json.loads((REPO / 'artifacts/example-grasp/workspace.json').read_text(encoding='utf8'))
root = Path(w['workspace']['path'])
state_path = root / '.solver-integration/state.json'
if not state_path.is_file():
    print(json.dumps({'phase': 'Agent has not validated/submitted in this environment yet'}))
    raise SystemExit(0)
state = json.loads(state_path.read_text(encoding='utf8'))
# The owned independent service exposes the same public protocol. Read its
# local token in memory, never print it or put it in a project/command line.
standard = w['cdp'].endswith(':9324')
data_root = REPO / ('.local/data' if standard else '.local/tmp/i18qa/d')
token = (data_root / 'solver-mpm-2.0.0/service.token').read_text(encoding='utf8').strip()
client = SolverIntegrationClient('http://127.0.0.1:' + ('18789' if standard else '19889'), token, state['workspace_id'])
for job_id in state.get('jobs', {}):
    job = client.job(job_id)
    print(json.dumps({'job_id':job_id,'status':job['status'],'progress':job.get('progress'),'error':job.get('error')}, ensure_ascii=False))
    if job['status'] not in {'succeeded', 'failed', 'cancelled', 'interrupted'}:
        continue
    try:
        manifest = client.results(job_id)
    except SolverIntegrationError as error:
        print(json.dumps({'result_status':error.status,'code':error.code}))
        continue
    folder = REPO / 'artifacts/example-grasp/public-jobs' / job_id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf8')
    print(json.dumps({'manifest_keys':list(manifest),'datasets':[(d['id'],d.get('sample_index',{}).get('count')) for d in manifest.get('datasets',[])], 'artifact_count':len(manifest.get('artifacts',[]))}))
