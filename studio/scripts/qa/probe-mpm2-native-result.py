"""Read the private native result controller/report without editing geometry."""
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'packages/solver-mcp/src'), str(ROOT / 'packages/solver-sdk/src')]
os.environ['PARTICRAFT_RUNTIME_ROOT'] = str(ROOT / '.local/tmp/i18qa/.local/runtime')
from tianix_solver_mcp import native_geometry as g

record = json.loads((ROOT / 'artifacts/native-modeling-efficiency/mpm2-dam-live/qa-window.json').read_text(encoding='utf8'))
directory = Path(record['directory'])
source = '''
from pathlib import Path
h=publish.__globals__
print("result manager",h.get("RESULTS"),"dispatch",h.get("load_results"))
print("state",h["RESULTS"].status())
print("UI errors",h["NATIVE_UI_ERRORS"])
for obj in App.ActiveDocument.Objects:
 switch=getattr(obj.ViewObject,"SwitchNode",None)
 print("geometry switch",obj.Name,obj.ViewObject.Visibility,type(switch),switch.whichChild.getValue() if switch is not None else None)
v=h["RESULTS"]
print("timer",v.timer.isActive(),"busy",v.is_busy(),"closed",v._closed,"capture",v._capturing)
print("current/pending/future",v.current is not None,v.pending,v.future)
print("native busy",bool(h["CURRENT_TASK"]),h["RESTORING"],h["CONTEXT_SWITCHING"])
print("views",Gui.activeDocument(),Gui.getDocument(App.ActiveDocument.Name),"parent",v.view_parent(),"controls",v.controls)
for sample in v.catalog["samples"][-1:]:
 p=Path(sample["cache_path"])
 print("cache file",repr(str(p)),len(str(p)),p.is_file(),p.exists())
 try: print("cache bytes",len(p.read_bytes()))
 except Exception as error: print("cache read error",repr(error))
 extended=Path(chr(92)*2+'?'+chr(92)+str(p))
 print("extended cache",extended.is_file(),len(extended.read_bytes()))
for w in Gui.getMainWindow().findChildren(h["QtWidgets"].QTextEdit):
 print("native report",w.objectName(),w.toPlainText()[-7000:])
'''
result = g.run_task(directory, dict(title='开发验收只读检查结果分派', source=source, wait_seconds=3))
out = ROOT / 'artifacts/mpm-2.0.0/native-view/dispatch-probe.json'
out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf8')
print(json.dumps(dict(task_id=result.get('task', {}).get('task_id'), path=str(out)), ensure_ascii=False))
