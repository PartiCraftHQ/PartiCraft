import json
from types import SimpleNamespace
import pytest
from tianix_solver_mcp.studio_mcp import StudioAdapter

def adapter():
    obj=StudioAdapter.__new__(StudioAdapter)
    obj._resolve_handle=lambda *args:'job-a'
    obj.client=SimpleNamespace(_request=lambda *args:(200,json.dumps(dict(fields=[dict(key='pressure'),dict(key='velocity_magnitude')],phases=['water'],frames=[{}, {}, {}])).encode(),{}))
    obj.publish_result_view=lambda command:command
    return obj

def test_last_frame_uses_manifest_and_no_solve():
    assert adapter().set_result_view(dict(field='velocity_magnitude',frame='last'))==dict(jobId='job-a',backend='mpm',field='velocity_magnitude',phase='all',frame=2)

@pytest.mark.parametrize('args',[dict(field='invented'),dict(field='pressure',frame=4),dict(field='pressure',frame=-1),dict(field='pressure',phase='solid')])
def test_unavailable_fields_frames_and_materials_are_rejected(args):
    with pytest.raises(ValueError):adapter().set_result_view(args)

def test_native_selection_cannot_fall_back_to_mpm():
    obj=StudioAdapter.__new__(StudioAdapter)
    obj.workflow=lambda *a,**k:dict(solver=dict(adapter='abaqus',id='abq'),mode='automatic')
    obj.compute_client=lambda:SimpleNamespace(state=lambda:{})
    obj.client=SimpleNamespace(_request=lambda *_a,**_k:pytest.fail('external selection reached MPM transport'))
    with pytest.raises(ValueError,match='Abaqus'):
        obj.invoke('run_simulation',dict(input_yaml='unrelated MPM model'))
