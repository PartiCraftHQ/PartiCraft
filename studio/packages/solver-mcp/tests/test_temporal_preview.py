import hashlib
import json
import numpy as np
import pytest
from tianix_solver_mcp import native_results, temporal_preview


def cache(tmp_path, ids, velocity, limits, suffix):
    cloud = dict(entity_ids=ids, topology_revision='same particles',
                 positions=[[0., 0., 0.]] * len(ids), fields={'velocity': velocity}, ranges={'velocity': limits})
    path=tmp_path/(suffix+'.json'); path.write_text(json.dumps(cloud))
    frame=dict(status='ready', point_cloud_path=str(path), point_cloud_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    return native_results.decoded_display_cache(frame,tmp_path)


def test_fixed_cohort_with_sequence_color_bounds_and_no_false_full_norm_range(tmp_path):
    a=cache(tmp_path,[1,9],[[0.,0.,0.],[3.,4.,0.]],dict(min=[-1.,-2.,0.],max=[4.,5.,0.]),'a')
    b=cache(tmp_path,[1,9],[[6.,8.,0.],[0.,0.,0.]],dict(min=[-3.,-4.,0.],max=[8.,9.,0.]),'b')
    r=temporal_preview.sequence_ranges([a,b],'job','revision','solid')
    assert r['ranges']['velocity|magnitude']==dict(min=0.,max=10.,scope='sequence-preview')
    assert r['ranges']['velocity|0']==dict(min=-3.,max=8.,scope='sequence-full')
    assert len(r['cohort_sha256_by_topology'])==1
    changed=cache(tmp_path,[2,8],[[1.,2.,0.],[3.,4.,0.]],{},'changed')
    with pytest.raises(ValueError,match='更换了粒子'):
        temporal_preview.sequence_ranges([a,changed],'job','revision','solid')


def test_byte_budget_reserves_worst_case_digits_and_honors_smaller_request():
    dataset=dict(fields=[dict(shape=[3]),dict(shape=[6]),dict(shape=[])])
    budget=temporal_preview.safe_budget(dataset,100000,8388608)
    assert budget * 27 * 14 + 65536 + 2048 * 3 <= 8388608
    assert temporal_preview.safe_budget(dataset,100,8388608)==100
