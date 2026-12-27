from pathlib import Path
import os,sys,json
repo=Path(__file__).resolve().parents[2];sys.path[:0]=[str(repo/'packages/solver-mcp/src'),str(repo/'packages/solver-sdk/src')];os.environ['PARTICRAFT_RUNTIME_ROOT']=str(repo/'.local/runtime')
from tianix_solver_mcp import native_geometry
w=json.loads((repo/'artifacts/example-grasp/workspace.json').read_text(encoding='utf8'));root=Path(w['workspace']['path'])
s='''
import time,json,numpy as np
from pathlib import Path
v=publish.__globals__['RESULTS'];assert v.current is not None and not v.playing and v.future is None
assert v.current['index']==len(v.catalog['samples'])-1
out=Path('reports/开发端核对-播放记录.json');record=dict(verification='developer controller integration; not internal AI acceptance or physical-button input',runs=[],source_job=v.catalog['job_id'])
QtCore=v.core;timer=QtCore.QTimer(v.window);timer.setInterval(20);run=[];started=time.monotonic();last=None;number=0;errors=[]
def observe():
    global run,started,last,number
    try:
        if v.current is not None and v.current['index']!=last:
            last=v.current['index'];run.append(dict(seconds=time.monotonic()-started,index=last,time=v.current['coordinates']['time']))
            for p in v.current.get('rigid_poses',[]):
                actual=np.array(v._rigid_transforms[p['body_id']][1].translation.getValue().getValue())
                if not np.allclose(actual,np.array(p['center_m'])*1000.,rtol=0,atol=.0001):errors.append(dict(index=last,body=p['name']))
        if time.monotonic()-started>1. and not v.playing and v.current['index']==len(v.catalog['samples'])-1:
            record['runs'].append(dict(seconds=time.monotonic()-started,observed_frames=len(run),frames=run,decoded_cache_entries=len(v._frame_cache._items),decoded_cache_bytes=v._frame_cache._bytes))
            if number==0:
                number=1;run=[];last=None;started=time.monotonic();v.play()
            else:
                timer.stop();record.update(passed=not errors and not v.error,rigid_pose_errors=errors,viewer_error=v.error);out.write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf8')
        elif time.monotonic()-started>40.:
            timer.stop();v.playing=False;v.play_button.setText('播放');record.update(passed=False,error='Playback did not finish within the observation window');out.write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf8')
    except Exception as e:
        timer.stop();record.update(passed=False,error=str(e));out.write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf8')
timer.timeout.connect(observe);publish.__globals__['EXAMPLE_PLAYBACK_QA']=(timer,observe,record);v.play();timer.start();print('Two actual controller playback passes started; no UI loop is blocked')
'''
r=native_geometry.run_task(root,dict(title='开发端核对：完整结果连续播放与刚体同步',source=s,wait_seconds=3));(repo/'artifacts/example-grasp/playback-start-qa.json').write_text(json.dumps(r,ensure_ascii=False,indent=2),encoding='utf8');print(json.dumps({'ok':r.get('ok'),'status':r.get('task',{}).get('status')}))
