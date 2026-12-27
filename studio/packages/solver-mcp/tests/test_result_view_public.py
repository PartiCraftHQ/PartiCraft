"""Public/legacy view dispatch contracts; no service, native GUI or solver runs."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from tianix_solver_mcp import integration_tools as tools, native_results, result_sources, studio_mcp


FIELD = 'solid.displacement_magnitude'


class Public:
    workspace_id = 'owned-workspace'

    def __init__(self, count=55):
        self.calls, self.assets = [], {}
        self.samples = [dict(id=f'sample-{i}', coordinates={'time': .95*i/(count-1)},
                            field_ids=[FIELD], representations=[dict(format_id='mpm.native.npz',
                            field_ids=[FIELD], metadata={'phase':'solid'})]) for i in range(count)]
        self.dataset = dict(id='solid', fields=[dict(id=FIELD, association=dict(spatial=True, entity_set='solid'))],
                            sample_index=dict(count=count, inline=deepcopy(self.samples[:128])))
        if count>128:
            self.dataset['sample_index']['artifact'] = self.asset('sample-index', {'samples':self.samples})
        self.manifest = dict(job_id='job-public', revision='a'*64, datasets=[self.dataset])

    def asset(self, key, value):
        raw = json.dumps(value).encode()
        self.assets[key] = raw
        return dict(artifact_id=key, sha256=hashlib.sha256(raw).hexdigest())

    def results(self, job_id, revision=None):
        self.calls.append(('public.results', job_id, revision))
        assert job_id == self.manifest['job_id']
        if revision is not None:
            assert revision == self.manifest['revision']
        return deepcopy(self.manifest)

    def artifact_json(self, reference):
        self.calls.append(('public.artifact_json', reference['artifact_id'], reference['sha256']))
        raw = self.assets[reference['artifact_id']]
        if hashlib.sha256(raw).hexdigest()!=reference['sha256']:
            raise ValueError('结果资产摘要不匹配')
        return json.loads(raw)


@pytest.fixture
def view(tmp_path, monkeypatch):
    client = Public()
    state = dict(workspace_id=client.workspace_id, job_id='job-public', jobs={'job-public':dict(status='succeeded')})
    tools._save(tmp_path, state)
    monkeypatch.setattr(studio_mcp.shared, '_project_root', lambda:tmp_path)
    monkeypatch.setattr(tools, '_client', lambda root:(client, tools._load(root)))
    reconciles = []
    monkeypatch.setattr(tools.engineering, 'reconcile', lambda root:reconciles.append(root))
    adapter = studio_mcp.StudioAdapter.__new__(studio_mcp.StudioAdapter)
    workflow_calls, shows = [], []
    workflow_state = dict(solver={'adapter':'mpm'}, mode='automatic', intentRevision=1)
    def workflow(route='/read', **args):
        workflow_calls.append((route, args))
        return workflow_state
    adapter.workflow = workflow
    adapter._resolve_handle = lambda *_:'job-public'
    def legacy_request(method, path, **_):
        client.calls.append(('legacy.GET', path))
        return 200, json.dumps(client.manifest).encode(), {}
    adapter.client = SimpleNamespace(_request=legacy_request)
    adapter.publish_result_view = lambda *_:pytest.fail('public command reached legacy view publication')
    def show(root, args, reader, job_id):
        shows.append(dict(args=deepcopy(args), reader=reader, job_id=job_id))
        return dict(ok=True, pending=True, job_id=job_id, field_id=args['field_id'], sample_id=args['sample_id'])
    monkeypatch.setattr(native_results, 'show', show)
    return SimpleNamespace(root=tmp_path, client=client, adapter=adapter, shows=shows,
                           workflow_calls=workflow_calls, workflow_state=workflow_state, reconciles=reconciles)


def call(v, **args):
    return v.adapter.invoke('set_result_view', {'field':FIELD, **args})


def test_actual_b08_public_field_reaches_native_without_old_v1(view):
    before = (view.root/'.solver-integration/state.json').read_bytes()
    result = call(view, frame='last')
    assert result['ok'] and result['pending'] and result['selection']['frame_index']==54
    assert view.shows[0]['args']==dict(dataset_id='solid', field_id=FIELD, frame_index=54, sample_id='sample-54')
    assert not [x for x in view.client.calls if x[0].startswith('legacy')]
    assert ('/show-native-result', {'jobId':'job-public'}) in view.workflow_calls
    assert (view.root/'.solver-integration/state.json').read_bytes()==before
    assert not (view.root/'.mpm-studio').exists()


@pytest.mark.parametrize('frame,expected', [('first',0), ('last',199), (127,127)])
def test_full200_index_over_inline128_uses_true_endpoints(view, frame, expected):
    public = Public(200)
    view.client.__dict__.update(public.__dict__)
    result = call(view, frame=frame, phase='solid')
    assert result['selection']['frame_index']==expected
    assert result['selection']['coordinates']['time']==pytest.approx(.95*expected/199)
    assert view.shows[0]['args']['sample_id']==f'sample-{expected}'
    assert ('public.artifact_json', 'sample-index', view.client.dataset['sample_index']['artifact']['sha256']) in view.client.calls
    assert not [x for x in view.client.calls if x[0].startswith('legacy')]


@pytest.mark.parametrize('frame', [-1,55,True,'54',None])
def test_invalid_full_index_frame_rejected_without_ui_change(view, frame):
    with pytest.raises(ValueError, match='时间帧'):
        call(view, frame=frame)
    assert not view.shows


def test_short_field_is_not_guessed_and_real_options_returned(view):
    with pytest.raises(ValueError, match=FIELD):
        call(view, field='displacement_magnitude')
    assert not view.shows


def test_non_spatial_field_cannot_be_disguised_as_cloud(view):
    view.client.dataset['fields'][0]['association']['spatial']=False
    with pytest.raises(ValueError, match='空间'):
        call(view)
    assert not view.shows


def test_field_missing_at_actual_selected_sample_is_not_replaced(view):
    view.client.dataset['sample_index']['inline'][-1]['field_ids']=[]
    with pytest.raises(ValueError, match='真实样本'):
        call(view)
    assert not view.shows


def test_wrong_phase_rejected_with_actual_phase_facts(view):
    with pytest.raises(ValueError, match='solid'):
        call(view, phase='water')
    assert not view.shows


@pytest.mark.parametrize('change', ['missing','conflicting'])
def test_phase_not_inferred_from_dataset_or_entity_set_or_field_name(view, change):
    samples=view.client.dataset['sample_index']['inline']
    if change=='missing':
        for item in samples:item['representations'][0]['metadata']={}
    else:
        samples[-1]['representations'][0]['metadata']['phase']='water'
    with pytest.raises(ValueError, match='证据不足'):
        call(view, phase='solid')
    assert not view.shows
    assert call(view, phase='all')['ok']  # Unfiltered exact field, not an assertion of material identity.


def duplicate_dataset(view):
    other=deepcopy(view.client.dataset);other['id']='actual-fluid-output'
    for item in other['sample_index']['inline']:item['representations'][0]['metadata']['phase']='water'
    view.client.manifest['datasets'].append(other)
    return other


def test_duplicate_actual_field_ids_need_true_phase_or_explicit_dataset(view):
    duplicate_dataset(view)
    with pytest.raises(ValueError, match='actual-fluid-output'):
        call(view)
    assert not view.shows
    result=call(view, phase='water')
    assert result['selection']['dataset_id']=='actual-fluid-output'
    assert result['selection']['field_id']==FIELD  # No renamed field or guessed prefix.


def test_dataset_id_can_explicitly_disambiguate_without_material_guess(view):
    other=duplicate_dataset(view)
    for item in other['sample_index']['inline']:item['representations'][0]['metadata']={}
    result=call(view, dataset_id='actual-fluid-output')
    assert result['selection']['dataset_id']=='actual-fluid-output'
    assert result['selection']['phase_facts']['unambiguous'] is False


@pytest.mark.parametrize('broken', ['missing','short','duplicate','sha'])
def test_incomplete_or_corrupt_index_never_uses_inline_as_last(view, broken):
    public=Public(200);view.client.__dict__.update(public.__dict__)
    index=view.client.dataset['sample_index']
    if broken=='missing':del index['artifact']
    elif broken=='sha':index['artifact']['sha256']='f'*64
    else:
        samples=deepcopy(view.client.samples)
        if broken=='short':samples.pop()
        else:samples[-1]['id']=samples[0]['id']
        index['artifact']=view.client.asset('sample-index', {'samples':samples})
    with pytest.raises(ValueError):call(view)
    assert not view.shows and not [x for x in view.client.calls if x[0].startswith('legacy')]


def test_public_read_failure_is_not_sent_to_legacy(view, monkeypatch):
    monkeypatch.setattr(view.client,'results',lambda *_a,**_k:(_ for _ in ()).throw(ValueError('source identity error')))
    with pytest.raises(ValueError, match='source identity'):
        call(view)
    assert not view.shows and not [x for x in view.client.calls if x[0].startswith('legacy')]


@pytest.mark.parametrize('receipt', [
    dict(ok=True,pending=True,display_requested=False,summary='engine starting'),
    dict(ok=True,status='superseded',display_requested=False),
    dict(ok=False,error='native failure'),
    dict(ok=True,request_id='actual-command-receipt'),
])
def test_native_receipt_is_not_promoted_to_displayed(view, monkeypatch, receipt):
    monkeypatch.setattr(native_results,'show',lambda *_:deepcopy(receipt))
    result=call(view)
    assert all(result[key]==value for key,value in receipt.items())
    assert result.get('status')==receipt.get('status')
    assert result.get('pending')==receipt.get('pending')
    assert result.get('display_requested')==receipt.get('display_requested')


def test_readonly_original_identity_survives_owned_same_job_and_different_workspace(view, monkeypatch):
    public=view.client
    solver=dict(id='mpm.partitioned.solid-water',version='2.0.0',build='original-build')
    profile=dict(id='mpm.explicit',version='2.0.0',schema_sha256='b'*64)
    frozen=dict(solver=solver,profile=profile)
    asset=public.asset('frozen-input',frozen)
    job=dict(job_id='job-public',workspace_id='original-workspace',status='succeeded',solver=solver,input_digest=asset['sha256'])
    public.manifest['provenance']=dict(solver=solver,profile=profile,input_digest=asset['sha256'])
    detail=dict(protocol='tianix-solver-integration/1.0.0',public_job=job,resolved_input=asset)
    public.job=lambda key:deepcopy(job)
    monkeypatch.setattr(result_sources,'SolverApiClient',lambda *_:SimpleNamespace(job_detail=lambda key:deepcopy(detail)))
    def client(_base,_token,workspace):
        assert workspace=='original-workspace'
        # The new transport is scoped to the original job, independent of the owned ledger.
        public.workspace_id = workspace
        return public
    monkeypatch.setattr(result_sources,'SolverIntegrationClient',client)
    reader,source=result_sources.open_reference(view.root,{'job_id':'job-public'})
    view.workflow_state['nativeResultView']=dict(jobId='job-public',readOnly=True,manifestRevision=source['manifest_revision'])
    original=(view.root/'.solver-integration/state.json').read_bytes()
    monkeypatch.setattr(tools,'_client',lambda *_:pytest.fail('owned current workspace stole readonly identity'))
    result=call(view,phase='solid')
    assert result['result_source']['solver']['version']=='2.0.0'
    assert result['result_source']['workspace_id']=='original-workspace'
    assert result['result_source']['geometry_association']=='unbound'
    assert isinstance(view.shows[0]['reader'],result_sources.ResultReader)
    assert not hasattr(view.shows[0]['reader'],'submit')
    assert (view.root/'.solver-integration/state.json').read_bytes()==original
    assert ('public.results','job-public',source['manifest_revision']) in public.calls


def test_external_backend_keeps_compute_display_despite_stale_mpm_ledger(view, monkeypatch):
    view.workflow_state['solver']={'adapter':'abaqus'}
    view.adapter.compute_client=lambda:SimpleNamespace(state=lambda:{'job_id':'compute-owned'},results=lambda _:dict(fields=[{'key':'U'}],frames=[{},{}],phases=[]))
    commands=[]
    view.adapter.publish_result_view=lambda command:commands.append(command) or command
    monkeypatch.setattr(tools,'set_result_view',lambda *_:pytest.fail('external backend fell into MPM public path'))
    result=view.adapter.invoke('set_result_view',{'field':'U','frame':'last'})
    assert result==dict(jobId='compute-owned',backend='compute',field='U',phase='all',frame=1)
    assert len(commands)==1 and not view.shows


def test_set_result_view_schema_keeps_common_contract_and_optional_dataset():
    contract=next(t[2] for t in studio_mcp.EXTRA_TOOLS if t[0]=='set_result_view')
    assert contract['required']==[] and contract['properties']['dataset_id']['type']=='string'
    assert contract['properties']['layers']['items']['required']==['dataset_id']
    assert contract['properties']['layers']['items']['properties']['coloring']['enum']==['scalar', 'solid']
    assert contract['properties']['source_format']['enum'] == ['auto', 'mpm.native.npz', 'mpm.native.vtu']
    assert 'default' not in contract['properties']['source_format']
