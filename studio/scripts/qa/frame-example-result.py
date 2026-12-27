from pathlib import Path
import os,sys,json
repo=Path(__file__).resolve().parents[2];sys.path[:0]=[str(repo/'packages/solver-mcp/src'),str(repo/'packages/solver-sdk/src')];os.environ['PARTICRAFT_RUNTIME_ROOT']=str(repo/'.local/runtime')
from tianix_solver_mcp import native_geometry
w=json.loads((repo/'artifacts/example-grasp/workspace.json').read_text(encoding='utf8'));root=Path(w['workspace']['path'])
source='''
import json,hashlib
from pathlib import Path
doc=App.ActiveDocument
assert len(doc.Objects)==59

def signatures():
    out={}
    for obj in doc.Objects:
        shape=getattr(obj,'Shape',None)
        out[obj.Name]=dict(placement=list(obj.Placement.toMatrix().A) if hasattr(obj,'Placement') else None,
            visible=bool(obj.ViewObject.Visibility),brep=hashlib.sha256(shape.exportBrepToString().encode()).hexdigest() if shape is not None and not shape.isNull() else None)
    return out
before=signatures()
view=Gui.getDocument(doc.Name).activeView()
data=json.loads(Path('results/前处理取景-夹持区近景.json').read_text(encoding='utf8'))
view.setCamera(data['camera']['getCamera'])
cam=view.getCameraNode();p=cam.position.getValue();cam.position.setValue(p[0],p[1],p[2]+9.);cam.height.setValue(120.)
assert before==signatures(),'Camera adjustment must not change source geometry or visibility'
controller=publish.__globals__['RESULTS']
record=dict(verification='developer QA',source_geometry_unchanged=True,objects=len(doc.Objects),result=controller.status(),camera=view.getCamera(),controls_height=controller.controls.height(),controls_hint=controller.controls.sizeHint().height(),controls_minimum=controller.controls.minimumSizeHint().height())
Path('reports/开发端核对-结果取景.json').write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf8')
print('Source geometry, all 59 BReps, placements and visibility unchanged; postprocessing camera set')
print('controls geometry/hint/minimum',record['controls_height'],record['controls_hint'],record['controls_minimum'])
'''
r=native_geometry.run_task(root,dict(title='开发端核对：真实夹持结果取景',source=source,wait_seconds=10));(repo/'artifacts/example-grasp/post-camera-qa.json').write_text(json.dumps(r,ensure_ascii=False,indent=2),encoding='utf8');print(json.dumps({'ok':r.get('ok'),'status':r.get('task',{}).get('status'),'error':r.get('error')},ensure_ascii=False))
