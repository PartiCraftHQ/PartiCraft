"""Developer QA against public completed results; not an internal-Agent acceptance."""
from pathlib import Path
import sys, json, time, subprocess, hashlib
repo=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(repo/'packages/solver-sdk/src'),str(repo/'packages/solver-mcp/src'),str(repo/'packages/preprocessing/src')]
from tianix_solver_sdk.integration import SolverIntegrationClient
from tianix_solver_mcp import integration_tools as tools, native_results
w=json.loads((repo/'artifacts/example-grasp/workspace.json').read_text(encoding='utf8'));root=Path(w['workspace']['path']);job_id='job-162c510c044c4cf6b3209d60b0c5acea'
state=tools._load(root);client=SolverIntegrationClient('http://127.0.0.1:18789',(repo/'.local/data/solver-mpm-2.0.0/service.token').read_text().strip(),state['workspace_id'])
last=None
for attempt in range(60):
    job=client.job(job_id)
    if job['status']!=last: print(json.dumps({'status':job['status']},ensure_ascii=False),flush=True);last=job['status']
    if job['status']=='succeeded':break
    if job['status'] in {'failed','cancelled','interrupted'}:raise RuntimeError(job['status'])
    time.sleep(10)
else:raise RuntimeError('Public result finalization is still pending; no partial result substituted')
manifest=client.results(job_id);assert manifest['complete'] is True
spatial=[d for d in manifest['datasets'] if any(f.get('association',{}).get('spatial') for f in d['fields'])];assert len(spatial)==1
samples=native_results.samples(client,spatial[0]);ids=[]
for s in samples:
    reps=[r for r in s['representations'] if (r['format_id'],r['format_version'])==('mpm.native.npz','1.0.0')];assert len(reps)==1;ids.append(reps[0]['artifact']['artifact_id'])
print(json.dumps({'complete':True,'frames':len(samples),'dataset':spatial[0]['id'],'time_end':samples[-1]['coordinates']['time'],'public_asset_GiB':sum(a.get('size_bytes',0) for a in manifest['artifacts'])/2**30}),flush=True)
tools._client=lambda _: (client,tools._load(root))
metadata_ids=[spatial[0]['sample_index']['artifact']['artifact_id']]+[a['artifact_id'] for a in manifest['artifacts'] if a['display_name'] in {'history.csv','geometry_scene.json','executed_case.yaml'}]
meta=tools.invoke(root,'download_solver_artifacts',dict(job_id=job_id,artifact_ids=metadata_ids));receipts=[meta['receipt_path']];index_path=next(f['path'] for f in meta['files'] if f['artifact_id']==metadata_ids[0])
for start in range(0,len(ids),16):
    result=tools.invoke(root,'download_solver_artifacts',dict(job_id=job_id,artifact_ids=ids[start:start+16]));receipts.append(result['receipt_path']);print(json.dumps({'downloaded':min(start+16,len(ids)),'of':len(ids),'cached':sum(f['cached'] for f in result['files'])}),flush=True)
record=dict(verification='developer QA; software internal AI currently blocked by provider credits',job_id=job_id,manifest_revision=manifest['revision'],dataset_id=spatial[0]['id'],frames=len(samples),receipts=receipts,index_path=index_path,manifest_path=str(root/'results'/job_id/'result-manifest.json'),history_path=next(f['path'] for f in meta['files'] if f.get('display_name')=='history.csv'))
report=repo/'artifacts/example-grasp/complete-result-qa.json';report.write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf8')
script=root/'scripts/轻压完整帧后处理-可重复.py';record['agent_authored_script_sha256']=hashlib.sha256(script.read_bytes()).hexdigest();run=subprocess.run([str(repo/'.local/runtime/python/python.exe'),str(script),'--manifest',record['manifest_path'],'--sample_index',index_path,'--receipts',','.join(receipts),'--out','reports/轻压帧统计.csv'],cwd=root,capture_output=True,encoding='utf8',errors='replace');record['analysis_returncode']=run.returncode;record['analysis_stdout']=run.stdout;record['analysis_stderr']=run.stderr;report.write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf8');print(json.dumps({'analysis_returncode':run.returncode,'stdout':run.stdout[-1600:],'stderr':run.stderr[-1000:]},ensure_ascii=False),flush=True);assert run.returncode==0
