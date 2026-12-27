"""Real independent HTTP client acceptance; no Electron, PartiCraft Desktop or Agent imports."""
import json
import os
from pathlib import Path
import secrets
import sys
import threading
import time
import subprocess
import queue
from tianix_solver_sdk.compute import ComputeClient

root=Path(__file__).resolve().parents[2]
directory=root/'.local/compute-http-acceptance'
key=secrets.token_hex(32)
directory.mkdir(parents=True,exist_ok=True)
log=(directory/'service.log').open('w',encoding='utf8')
process=subprocess.Popen([sys.executable,'-I','-u','-m','tianix_compute.server','--port','0','--state-dir',str(directory/'service')],
    env={**os.environ,'SOLVER_API_KEY':key},stdout=subprocess.PIPE,stderr=log,text=True,encoding='utf8',creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
messages=queue.Queue();threading.Thread(target=lambda:messages.put(process.stdout.readline()),daemon=True).start()
ready=json.loads(messages.get(timeout=15))
client=ComputeClient('http://127.0.0.1:'+str(ready['port']),key)
report=dict(started=time.strftime('%Y-%m-%d %H:%M:%S'),discovery=[],runs=[])
try:
    client.discover(); previous=''
    while True:
        state=client.discovery()
        if state.get('message')!=previous:
            previous=state.get('message'); print(json.dumps(state,ensure_ascii=False),flush=True)
        if state['status']!='running': break
        time.sleep(1)
    report['discovery']=client.installations()
    for install in report['discovery']:
        if install['id']=='mpm' or install['status']!='ready': continue
        client.register_workspace(directory/'中文项目 independent client'/install['id'])
        # New input with a different dimension and force, never reuse the probe output.
        model=json.loads((root/'examples/finite-element/block-tension.json').read_text(encoding='utf8')); model['mesh']['size']=[.2,.03,.03]; model['mesh']['divisions']=[8,3,3]
        model['loads']=[dict(axis=0,value=.2,force=[12,0,0])]; model['assumptions']=['SI，线弹性，小变形；端面节点均分合力。']
        uploaded=client.upload_model(model)
        validation=client.validate_model(uploaded['file_id'],install['id'])
        job=client.submit(validation['validation_id'],'independent-'+uploaded['file_id'])
        repeat=client.submit(validation['validation_id'],'independent-'+uploaded['file_id'])
        assert job['job_id']==repeat['job_id']
        job=client.wait(job['job_id'],3600)
        assert job['status']=='completed',job
        result=client.results(job['job_id']); frame=client.call('GET',f"/v1/jobs/{job['job_id']}/frames/{len(result['frames'])-1}")
        assert frame['ranges']['displacement_magnitude'][1]>0
        expected=12*.2/(2e11*.03*.03)
        actual=frame['ranges']['displacement_magnitude'][1]
        assert .7<actual/expected<1.3,(actual,expected)
        artifact=next(a for a in result['artifacts'] if a['filename'].endswith(('.odb','.rst')))
        content=client._request('GET',f"/v1/jobs/{job['job_id']}/artifacts/{artifact['filename']}")[1]
        assert len(content)==artifact['size'] and len(content)>100
        report['runs'].append(dict(installation=install['label'],job=job['job_id'],elapsed=job['elapsed_seconds'] if 'elapsed_seconds' in job else None,
                                  nodes=validation['node_count'],elements=validation['element_count'],fields=result['fields'],displacement=actual,axial_reference=expected,download_bytes=len(content)))
        print(json.dumps(report['runs'][-1],ensure_ascii=False),flush=True)
finally:
    if process.poll() is None:
        if os.name=='nt': subprocess.run([str(Path(os.environ['SystemRoot'])/'System32/taskkill.exe'),'/PID',str(process.pid),'/T','/F'],capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW)
        else: process.terminate()
        process.wait(timeout=15)
    log.close()
    target=root/'artifacts/compute/http-acceptance.json';target.parent.mkdir(parents=True,exist_ok=True)
    target.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
