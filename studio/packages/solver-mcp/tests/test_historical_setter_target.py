"""An existing displayed result remains the target when another job is queued."""
from copy import deepcopy
import json
from pathlib import Path

import pytest
from tianix_solver_mcp import integration_tools as tools,native_results,native_geometry
from test_result_view_source_selection import selected,actual
from test_readonly_engineering import historical

RESULT_CONTEXT=tools._result_context

pytestmark = pytest.mark.usefixtures('public_cpu_reader')


def test_displayed_history_is_target_while_current_compute_job_is_new_and_queued(selected,monkeypatch):
    root,client,activate,calls=selected
    activate('mpm.native.npz','water.pressure')
    state=dict(workspace_id='workspace-unit',job_id='job-new-queued',jobs={'job-public':{},'job-new-queued':{}})
    tools._save(root,state)
    state_path=root/'.solver-integration/state.json';before=state_path.read_bytes();original=client.results
    def results(job_id, *, revision=None):
        if job_id=='job-new-queued':raise ValueError('RESULT_NOT_READY: current compute job is queued')
        assert revision == client.manifest['revision']
        return original(job_id, revision=revision)
    monkeypatch.setattr(client,'results',results)
    monkeypatch.setattr(tools,'_result_context',RESULT_CONTEXT)
    monkeypatch.setattr(tools,'_client',lambda *_:(client,deepcopy(state)))
    result=tools.set_result_view(root,dict(field='water.pressure',frame='last',color_range='auto'),{})
    catalog,_frame=actual(result)
    assert catalog['job_id']=='job-public' and calls[-1]['source_format']=='mpm.native.npz'
    assert calls[-1]['color_range']=='auto' and state_path.read_bytes()==before


@pytest.mark.parametrize('condition', ['pending','exporting','error'])
def test_live_display_busy_or_real_error_never_falls_back_to_another_job(tmp_path,monkeypatch,condition):
    live=dict(job_id='job-history',manifest_revision='a'*64,available=True,enabled=True,
              sample_id='old',pending=False,error=None,export={})
    if condition=='pending':live.update(pending=True,requested_job_id='job-loading')
    if condition=='exporting':live['export']=dict(busy=True)
    if condition=='error':live['error']='actual missing public field'
    monkeypatch.setattr(native_results,'active',lambda *_:None if live['error'] else deepcopy(live))
    monkeypatch.setattr(native_results,'view_state',lambda *_:deepcopy(live))
    monkeypatch.setattr(tools,'_result_context',lambda *_:pytest.fail('must not resolve an unrelated current job'))
    if condition=='pending':
        # Q-022: a pending display is a queryable state, still without switching jobs.
        response=tools.set_result_view(tmp_path,dict(field='solid.displacement_magnitude'),{})
        assert response['pending'] and response['status']=='loading' and response['requested_job_id']=='job-loading'
        return
    with pytest.raises(ValueError):tools.set_result_view(tmp_path,dict(field='solid.displacement_magnitude'),{})


def test_cold_native_reuses_verified_saved_display_catalog(selected,monkeypatch):
    root,client,activate,calls=selected
    path,catalog,_=activate('mpm.native.npz','water.pressure')
    base=native_geometry.provider_paths(root,'native')
    native_geometry.atomic_json(base/'result-view.json',dict(catalog_path=str(path),enabled=True))
    monkeypatch.setattr(native_results,'active',lambda *_:None)
    monkeypatch.setattr(native_results,'view_state',lambda *_:None)
    original=tools._result_context;seen=[]
    def resolve(root,args):seen.append(deepcopy(args));return original(root,args)
    monkeypatch.setattr(tools,'_result_context',resolve)
    response=tools.set_result_view(root,dict(field='water.pressure',frame='last',color_range=dict(min=0,max=100)),{})
    selected_catalog,_=actual(response)
    assert seen[-1]['job_id']=='job-public'
    assert seen[-1]['manifest_revision']==client.manifest['revision']
    assert selected_catalog['dataset']['id']==catalog['dataset']['id']=='water'
    assert calls[-1]['source_format']=='mpm.native.npz' and calls[-1]['color_range']==dict(min=0,max=100)


def test_corrupt_or_outside_saved_display_is_reported_without_current_compute_fallback(tmp_path,monkeypatch):
    monkeypatch.setattr(native_results,'active',lambda *_:None)
    monkeypatch.setattr(native_results,'view_state',lambda *_:None)
    base=native_geometry.provider_paths(tmp_path,'native')
    native_geometry.atomic_json(base/'result-view.json',dict(catalog_path=str(tmp_path/'outside.json')))
    monkeypatch.setattr(tools,'_result_context',lambda *_:pytest.fail('must not silently switch source'))
    with pytest.raises(ValueError):tools.set_result_view(tmp_path,dict(field='water.pressure'),{})


def test_no_live_or_saved_display_keeps_the_existing_normal_default(tmp_path,monkeypatch):
    monkeypatch.setattr(native_results,'active',lambda *_:None)
    monkeypatch.setattr(native_results,'view_state',lambda *_:None)
    marker=dict(ordinary='workflow')
    context,current=tools._selected_result_view(tmp_path,marker)
    assert context==marker and current is None


def test_persisted_workflow_selection_routes_exact_job_without_changing_compute_default(tmp_path,monkeypatch):
    monkeypatch.setattr(native_results,'active',lambda *_:None)
    monkeypatch.setattr(native_results,'view_state',lambda *_:None)
    context=dict(nativeResultView=dict(jobId='job-readonly-history',manifestRevision='b'*64,readOnly=True))
    target,current=tools._selected_result_view(tmp_path,context)
    assert target['job_id']=='job-readonly-history' and target['manifest_revision']=='b'*64
    assert target['nativeResultView']==context['nativeResultView'] and current is None


def test_verified_view_revision_mismatch_is_never_relabelled_as_newer_result(selected,monkeypatch):
    root,client,activate,_=selected;activate()
    current=native_results.active(root)
    current['manifest_revision']='c'*64
    monkeypatch.setattr(native_results,'active',lambda *_:deepcopy(current))
    with pytest.raises(ValueError,match='版本'):tools.set_result_view(root,dict(field='water.pressure',frame='last'),{})


def test_persisted_readonly_history_uses_existing_admitted_reader_without_rebinding_compute(historical,monkeypatch):
    h=historical
    state=dict(workspace_id='current-workspace',job_id='job-new-queued',jobs={'job-new-queued':{}})
    tools._save(h.root,state)
    path=h.root/'.solver-integration/state.json';before=path.read_bytes()
    monkeypatch.setattr(native_results,'active',lambda *_:None)
    monkeypatch.setattr(native_results,'view_state',lambda *_:None)
    context=dict(nativeResultView=dict(jobId=h.source['job_id'],manifestRevision=h.source['manifest_revision'],readOnly=True))
    target,current=tools._selected_result_view(h.root,context)
    reader,_state,job,source=RESULT_CONTEXT(h.root,target)
    assert job==h.source['job_id'] and source['read_only'] is True and current is None
    assert reader.results(job)['revision']==h.source['manifest_revision']
    assert not hasattr(reader,'submit') and not hasattr(reader,'command')
    assert path.read_bytes()==before
