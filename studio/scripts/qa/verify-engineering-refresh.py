"""Audit actual background refresh using durable receipts, without HTTP or polling the solver."""
from pathlib import Path
import json
import hashlib

ROOT=Path(__file__).resolve().parents[2]
OUT=ROOT/'artifacts/engineering-workspace'
read=lambda path:json.loads(Path(path).read_text(encoding='utf-8-sig'))
update=read(OUT/'agent-update.json')
assert update['passed']
calls=update['final']['calls'][update['baselineCalls']:]
assert not any(call['name'].split('__')[-1] in ('get_solver_job','get_job_status','get_results','get_solver_results') for call in calls)
submission=next(call for call in calls if call['name'].endswith('__submit_solver_job'))
response=next(item['structuredContent'] for item in update['final']['responses'] if item['requestId']==submission['requestId'])
job_id=response['job_id']
directory=Path(update['qa']['directory'])
assert directory.is_relative_to(ROOT/'.local/tmp/i18qa/engineeringqa')
registry=read(directory/'.solver-integration/state.json')
receipt=read(directory/'.particraft/engineering/job-status'/(job_id+'.json'))
tree=read(directory/'.particraft/engineering/tree.json')
manifest=read(directory/'results'/job_id/'result-manifest.json')
node=next(item for item in tree['nodes'] if item.get('kind')=='job' and item.get('job_id')==job_id)
assert registry['jobs'][job_id]['status'] not in ('succeeded','failed','cancelled')
assert receipt['status']==receipt['job']['status']=='succeeded' and receipt['job']['job_id']==job_id
assert node['status']=='succeeded' and node['freshness']=='current'
assert manifest['job_id']==job_id and manifest['complete']
result=next(item for item in tree['nodes'] if item.get('kind')=='result' and item.get('job_id')==job_id)
assert result['status']=='current'
output=dict(passed=True,job_id=job_id,agent_waited_or_polled=False,
 registry_kept_submission_status=registry['jobs'][job_id]['status'],
 authoritative_background_receipt=receipt,tree_job=node,tree_result=result,
 manifest_sha256=hashlib.sha256((directory/'results'/job_id/'result-manifest.json').read_bytes()).hexdigest(),
 dataset_ids=[item['id'] for item in manifest['datasets']],
 refresh=read(directory/'.particraft/engineering/status-refresh.json'))
(OUT/'background-refresh.json').write_text(json.dumps(output,ensure_ascii=False,indent=2),encoding='utf8')
print(json.dumps(dict(passed=True,job_id=job_id,agent_polled=False,tree_status=node['status'],freshness=node['freshness']),ensure_ascii=False))
