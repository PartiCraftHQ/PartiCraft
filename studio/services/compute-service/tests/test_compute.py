import copy
import io
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from tianix_compute.store import ComputeStore,PROBE_MODEL
from tianix_compute.server import handler
from tianix_solver_sdk.compute import ComputeClient
from tianix_fem import prepare_model,abaqus_input,mapdl_input

ABAQUS_DECK_INPUT = {
    'schema_version': 'abaqus-deck/v1',
    'title': '带用户关键字的前处理测试',
    'deck': '*HEADING\n*AMPLITUDE,NAME=RAMP\n0.,0.,1.,1.\n*NODE\n1,0,0,0\n2,1,0,0\n3,1,1,0\n4,0,1,0\n5,0,0,1\n6,1,0,1\n7,1,1,1\n8,0,1,1\n*ELEMENT,TYPE=C3D8\n1,1,2,3,4,5,6,7,8\n*STEP\n*STATIC\n*END STEP\n',
}

class InputTests(unittest.TestCase):
    def test_closed_surface_without_internal_faces(self):
        model=prepare_model(PROBE_MODEL)
        self.assertEqual(len(model['elements']),2)
        self.assertEqual(len(model['geometry']['mesh_faces']),10)
        counts={}
        for face in model['geometry']['mesh_faces']:
            for i in range(len(face)):
                edge=tuple(sorted((face[i],face[(i+1)%len(face)])));counts[edge]=counts.get(edge,0)+1
        self.assertEqual(set(counts.values()),{2})
    def test_never_silently_ignore_physics_or_substitute_mesh(self):
        for key,value in [('contact',{}),('analysis','dynamic'),('units','mm'),('mesh',dict(type='stl',filename='user.stl'))]:
            model=copy.deepcopy(PROBE_MODEL);model[key]=value
            with self.assertRaises(ValueError): prepare_model(model)
    def test_nonfinite_values_and_degenerate_elements(self):
        model=copy.deepcopy(PROBE_MODEL);model['material']['E']=float('nan')
        with self.assertRaises(ValueError): prepare_model(model)
        model=copy.deepcopy(PROBE_MODEL);model['mesh']=dict(type='explicit',cell_type='tet4',nodes=[[0,0,0],[1,0,0],[0,1,0],[1,1,0]],elements=[[0,1,2,3]])
        with self.assertRaises(ValueError): prepare_model(model)
    def test_force_is_conserved_and_current_mesh_reaches_both_generators(self):
        model=copy.deepcopy(PROBE_MODEL);model['loads'].append(copy.deepcopy(model['loads'][0]))
        prepared=prepare_model(model);abaqus=abaqus_input(prepared);mapdl=mapdl_input(prepared)
        loads=abaqus.split('*Cload\n')[1].split('*Output')[0].strip().splitlines()
        self.assertAlmostEqual(sum(float(line.split(',')[2]) for line in loads),2)
        self.assertIn('ET,1,185',mapdl)
        self.assertIn('*Element, type=C3D8',abaqus)

    def test_open_abaqus_deck_profile_is_validated_without_whitelisting_keywords(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            store = ComputeStore(directory/'service','http://127.0.0.1:9','test-only-token-long',protected=[directory/'product'])
            store.data['installations']['test-abaqus']=dict(id='test-abaqus',adapter='abaqus',executable='test.exe',version='test',label='test',status='ready')
            workspace = store.register(directory/'project')
            uploaded = store.upload(workspace['workspace_id'], ABAQUS_DECK_INPUT)
            validation = store.validate(workspace['workspace_id'], uploaded['file_id'], 'test-abaqus')
            prepared = validation['prepared']
            self.assertEqual(prepared['schema_version'], 'abaqus-deck/v1')
            self.assertIn('AMPLITUDE', prepared['keywords'])
            self.assertEqual(prepared['node_count'], 8)
            self.assertEqual(prepared['element_count'], 1)
            self.assertIn('*AMPLITUDE,NAME=RAMP', (Path(store.data['validations'][validation['validation_id']]['path'])/'model.inp').read_text())
            inspected = store.inspect_validation(workspace['workspace_id'], validation['validation_id'])
            self.assertEqual(inspected['mesh_summary']['element_count'], 1)
            self.assertEqual(inspected['mesh_summary']['element_types'], ['C3D8'])
            store.close()

    def test_abaqus_local_edit_returns_revision_diff_and_preserves_unknown_blocks(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            store = ComputeStore(directory/'service','http://127.0.0.1:9','test-only-token-long',protected=[directory/'product'])
            store.data['installations']['test-abaqus']=dict(id='test-abaqus',adapter='abaqus',executable='test.exe',version='test',label='test',status='ready')
            workspace = store.register(directory/'project')
            uploaded = store.upload(workspace['workspace_id'], ABAQUS_DECK_INPUT)
            validation = store.validate(workspace['workspace_id'], uploaded['file_id'], 'test-abaqus')
            revision = store.edit_validation(workspace['workspace_id'], validation['validation_id'], [
                {'action':'replace','keyword':'STATIC','text':'*STATIC\n0.02, 2.0'},
                {'action':'append','text':'*CONTACT\nPAIR_A, PAIR_B'},
            ], title='局部修改后的模型')
            self.assertEqual(revision['revision_of'], validation['validation_id'])
            self.assertEqual(revision['diff']['schema_version'], 'abaqus-deck-diff/v1')
            self.assertIn('STATIC', revision['diff']['changed_keywords'])
            self.assertIn('CONTACT', revision['diff']['changed_keywords'])
            input_path = Path(store.data['validations'][revision['validation_id']]['path'])/'model.inp'
            edited = input_path.read_text(encoding='utf8')
            self.assertIn('*AMPLITUDE,NAME=RAMP', edited)
            self.assertIn('*CONTACT\nPAIR_A, PAIR_B', edited)
            self.assertEqual(store.data['validations'][revision['validation_id']]['revision_of'], validation['validation_id'])
            store.close()

    def test_nested_abaqus_assets_survive_preflight_and_submission_snapshots(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            store = ComputeStore(directory/'service','http://127.0.0.1:9','test-only-token-long',protected=[directory/'product'])
            store.data['installations']['test-abaqus']=dict(id='test-abaqus',adapter='abaqus',executable='test.exe',version='test',label='test',status='ready')
            workspace = store.register(directory/'project')
            model = dict(ABAQUS_DECK_INPUT, user_subroutine='subroutines/umat.for',
                         assets=[{'path':'subroutines/umat.for','content':'      subroutine umat\n'}])
            uploaded = store.upload(workspace['workspace_id'], model)
            validation = store.validate(workspace['workspace_id'], uploaded['file_id'], 'test-abaqus')
            validation_path = Path(store.data['validations'][validation['validation_id']]['path'])
            self.assertTrue((validation_path/'subroutines'/'umat.for').is_file())
            def fake_preflight(installation, work, run, progress):
                self.assertTrue((work/'subroutines'/'umat.for').is_file())
                return {'status':'passed','message':'ok'}
            store.adapters['abaqus'].preflight = fake_preflight
            self.assertEqual(store.preflight(workspace['workspace_id'], validation['validation_id'])['status'], 'passed')
            with patch.object(store, '_launch'):
                job = store.submit(workspace['workspace_id'], validation['validation_id'], 'nested-assets')
            self.assertTrue((Path(job['directory'])/'subroutines'/'umat.for').is_file())
            store.close()

    def test_project_asset_refs_are_materialized_without_inline_base64(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            store = ComputeStore(directory/'service','http://127.0.0.1:9','test-only-token-long',protected=[directory/'product'])
            store.data['installations']['test-abaqus']=dict(id='test-abaqus',adapter='abaqus',executable='test.exe',version='test',label='test',status='ready')
            workspace = store.register(directory/'project')
            (directory/'project'/'models').mkdir()
            (directory/'project'/'models'/'mesh.inc').write_text('1, 2, 3\n', encoding='ascii')
            model = dict(ABAQUS_DECK_INPUT, asset_refs=[{'source':'models/mesh.inc','path':'mesh.inc'}])
            uploaded = store.upload(workspace['workspace_id'], model)
            validation = store.validate(workspace['workspace_id'], uploaded['file_id'], 'test-abaqus')
            validation_path = Path(store.data['validations'][validation['validation_id']]['path'])
            self.assertEqual((validation_path/'mesh.inc').read_text(encoding='ascii'), '1, 2, 3\n')
            self.assertIn('mesh.inc', validation['prepared']['assets'])
            store.close()

    def test_project_asset_refs_preserve_recursive_include_closure(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            store = ComputeStore(directory/'service','http://127.0.0.1:9','test-only-token-long',protected=[directory/'product'])
            store.data['installations']['test-abaqus']=dict(id='test-abaqus',adapter='abaqus',executable='test.exe',version='test',label='test',status='ready')
            workspace = store.register(directory/'project')
            models = directory/'project'/'models'; models.mkdir()
            (models/'main.inc').write_text('*INCLUDE, INPUT=nested.inc\n', encoding='utf8')
            (models/'nested.inc').write_text('*NODE\n1,0,0,0\n', encoding='utf8')
            model = dict(ABAQUS_DECK_INPUT, deck='*HEADING\n*INCLUDE, INPUT=parts/main.inc\n',
                         asset_refs=[
                             {'source':'models/main.inc','path':'parts/main.inc'},
                             {'source':'models/nested.inc','path':'parts/nested.inc'},
                         ])
            uploaded = store.upload(workspace['workspace_id'], model)
            validation = store.validate(workspace['workspace_id'], uploaded['file_id'], 'test-abaqus')
            dependencies = validation['prepared']['include_dependencies']
            self.assertEqual(dependencies, [
                {'source':'<model.inp>','path':'parts/main.inc'},
                {'source':'parts/main.inc','path':'parts/nested.inc'},
            ])
            store.close()

    def test_geometry_preview_is_visible_but_cannot_be_submitted(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            store = ComputeStore(directory/'service','http://127.0.0.1:9','test-only-token-long',protected=[directory/'product'])
            store.data['installations']['test-abaqus']=dict(id='test-abaqus',adapter='abaqus',executable='test.exe',version='test',label='test',status='ready')
            workspace = store.register(directory/'project')
            preview = dict(ABAQUS_DECK_INPUT, purpose='geometry-preview')
            uploaded = store.upload(workspace['workspace_id'], preview)
            validation = store.validate(workspace['workspace_id'], uploaded['file_id'], 'test-abaqus')
            self.assertTrue(store.data['validations'][validation['validation_id']]['geometry_only'])
            self.assertTrue(store.state(workspace['workspace_id']).get('geometry_only'))
            with self.assertRaisesRegex(ValueError, '几何预览'):
                store.submit(workspace['workspace_id'], validation['validation_id'], 'preview-must-not-run')
            store.close()

    def test_abaqus_preflight_uses_isolated_copy_and_does_not_change_input_snapshot(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            store = ComputeStore(directory/'service','http://127.0.0.1:9','test-only-token-long',protected=[directory/'product'])
            store.data['installations']['test-abaqus']=dict(id='test-abaqus',adapter='abaqus',executable='test.exe',version='test',label='test',status='ready')
            workspace = store.register(directory/'project')
            uploaded = store.upload(workspace['workspace_id'], ABAQUS_DECK_INPUT)
            validation = store.validate(workspace['workspace_id'], uploaded['file_id'], 'test-abaqus')
            adapter = store.adapters['abaqus']
            def fake_preflight(installation, work, run, progress):
                assert (work/'model.inp').is_file()
                (work/'model.dat').write_text('Abaqus data check complete')
                return {'status': 'passed', 'message': 'ok', 'report': 'model.dat', 'log': 'datacheck.log'}
            adapter.preflight = fake_preflight
            result = store.preflight(workspace['workspace_id'], validation['validation_id'])
            self.assertEqual(result['status'], 'passed')
            source_path = Path(store.data['validations'][validation['validation_id']]['path'])/'model.inp'
            self.assertIn('*AMPLITUDE,NAME=RAMP', source_path.read_text())
            self.assertEqual(store.data['validations'][validation['validation_id']]['last_preflight']['status'], 'passed')
            store.close()

    def test_abaqus_preflight_returns_diagnostics_after_a_vendor_failure(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            store = ComputeStore(directory/'service','http://127.0.0.1:9','test-only-token-long',protected=[directory/'product'])
            store.data['installations']['test-abaqus']=dict(id='test-abaqus',adapter='abaqus',executable='test.exe',version='test',label='test',status='ready')
            workspace = store.register(directory/'project')
            uploaded = store.upload(workspace['workspace_id'], ABAQUS_DECK_INPUT)
            validation = store.validate(workspace['workspace_id'], uploaded['file_id'], 'test-abaqus')
            def failed_preflight(installation, work, run, progress):
                (work/'datacheck.log').write_text('ERROR: invalid keyword at line 3')
                raise ValueError('solver rejected input')
            store.adapters['abaqus'].preflight = failed_preflight
            result = store.preflight(workspace['workspace_id'], validation['validation_id'])
            self.assertEqual(result['status'], 'failed')
            self.assertIn('invalid keyword', result['diagnostics'])
            self.assertEqual(result['diagnostic_summary']['category'], 'input_deck')
            self.assertTrue((directory/'project'/result['diagnostic_report']).is_file())
            self.assertEqual(result['diagnostic_summary']['locations'][0]['line'], 3)
            raw_artifact = directory/'project'/result['artifacts'][1]
            self.assertTrue(raw_artifact.is_file())
            report = json.loads((directory/'project'/result['diagnostic_report']).read_text(encoding='utf8'))
            self.assertIn(result['artifacts'][1], report['diagnostics']['artifacts'])
            self.assertEqual(store.data['validations'][validation['validation_id']]['last_preflight']['status'], 'failed')
            blocked = store.preflight(workspace['workspace_id'], validation['validation_id'])
            self.assertEqual(blocked['status'], 'failed')
            self.assertTrue(blocked['retry_blocked'])
            self.assertEqual(blocked['diagnostic_report'], result['diagnostic_report'])
            self.assertIn('未重复调用', blocked['message'])
            store.close()

    def test_open_abaqus_job_can_complete_with_raw_odb_when_preview_has_no_frames(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            store = ComputeStore(directory/'service','http://127.0.0.1:9','test-only-token-long',protected=[directory/'product'])
            store.data['installations']['test-abaqus']=dict(id='test-abaqus',adapter='abaqus',executable='test.exe',version='test',label='test',status='ready')
            workspace = store.register(directory/'project')
            uploaded = store.upload(workspace['workspace_id'], ABAQUS_DECK_INPUT)
            validation = store.validate(workspace['workspace_id'], uploaded['file_id'], 'test-abaqus')
            with patch.object(store, '_launch'):
                job = store.submit(workspace['workspace_id'], validation['validation_id'], 'raw-odb')
            adapter = store.adapters['abaqus']
            def fake_execute(installation, work, run, progress):
                (work/'model.odb').write_bytes(b'raw odb')
                (work/'preview').mkdir(exist_ok=True)
                manifest = {'fields': [], 'frames': [], 'raw_results_only': True,
                            'notes': ['native odb'], 'representation': 'abaqus-native-odb'}
                (work/'preview'/'manifest.json').write_text(json.dumps(manifest), encoding='utf8')
                return manifest
            adapter.execute = fake_execute
            store.execute(job['job_id'], threading.Event())
            self.assertEqual(store.data['jobs'][job['job_id']]['status'], 'completed')
            results = store.results(workspace['workspace_id'], job['job_id'])
            self.assertTrue(any(item['filename'] == 'model.odb' for item in results['artifacts']))
            store.close()

    def test_abaqus_document_inspection_and_edit_create_a_new_validation_revision(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            store = ComputeStore(directory/'service','http://127.0.0.1:9','test-only-token-long',protected=[directory/'product'])
            store.data['installations']['test-abaqus']=dict(id='test-abaqus',adapter='abaqus',executable='test.exe',version='test',label='test',status='ready')
            workspace = store.register(directory/'project')
            uploaded = store.upload(workspace['workspace_id'], ABAQUS_DECK_INPUT)
            validation = store.validate(workspace['workspace_id'], uploaded['file_id'], 'test-abaqus')
            inspected = store.inspect_validation(workspace['workspace_id'], validation['validation_id'])
            self.assertIn('AMPLITUDE', inspected['keywords'])
            edited = store.edit_validation(workspace['workspace_id'], validation['validation_id'], [
                {'action': 'append', 'text': '*COMMENT\nkept by the document editor'},
            ])
            self.assertNotEqual(edited['validation_id'], validation['validation_id'])
            self.assertEqual(edited['revision_of'], validation['validation_id'])
            new_record = store.data['validations'][edited['validation_id']]
            self.assertIn('*COMMENT', (Path(new_record['path'])/'model.inp').read_text())
            store.close()

class ApiTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.store=ComputeStore(self.root/'service','http://127.0.0.1:9','test-only-token-long',protected=[self.root/'product'])
        self.store.data['installations']['test-abaqus']=dict(id='test-abaqus',adapter='abaqus',executable='test.exe',version='test',label='test',status='ready')
        self.server=ThreadingHTTPServer(('127.0.0.1',0),handler(self.store,'test-only-token-long','http://127.0.0.1:9','test-only-token-long'))
        threading.Thread(target=self.server.serve_forever,daemon=True).start()
        self.url='http://127.0.0.1:'+str(self.server.server_port)
        self.client=ComputeClient(self.url,'test-only-token-long');self.client.register_workspace(self.root/'project 中文')
    def tearDown(self):
        self.store.close();self.server.shutdown();self.server.server_close();self.temp.cleanup()
    def prepare(self):
        uploaded=self.client.upload_model(PROBE_MODEL)
        return self.client.validate_model(uploaded['file_id'],'test-abaqus')
    def prepare_open_abaqus(self):
        uploaded=self.client.upload_model(ABAQUS_DECK_INPUT)
        return self.client.validate_model(uploaded['file_id'],'test-abaqus')
    def test_authenticated_and_no_implicit_configuration(self):
        with self.assertRaises(HTTPError) as error: urlopen(self.url+'/compute/v1/installations')
        self.assertEqual(error.exception.code,401)
        self.assertEqual(self.client.discovery()['status'],'idle')
        self.assertEqual(self.client.installations()[0]['id'],'test-abaqus')
    def test_old_numerical_routes_are_retired_instead_of_forwarded_to_an_engine(self):
        for route,method,payload in [
            ('/v1/geometries/model','GET',None),
            ('/v1/jobs','POST',b'{"old_input":"must not execute"}'),
        ]:
            with self.subTest(route=route):
                request=Request(self.url+route,method=method,data=payload,headers={'Authorization':'Bearer test-only-token-long','Origin':'http://localhost:5173'})
                with patch('tianix_compute.server.urlopen',side_effect=AssertionError('Retired execution must never reach upstream')):
                    with self.assertRaises(HTTPError) as error: urlopen(request)
                    self.assertEqual(error.exception.code,410)
                    self.assertEqual(json.loads(error.exception.read())['code'],'LEGACY_EXECUTION_RETIRED')
    def test_streamed_external_artifact_has_cors_and_preserves_authorization(self):
        file=self.root/'result.bin';file.write_bytes(b'actual result bytes')
        route=self.url+'/compute/v1/jobs/job/artifacts/result.bin'
        with patch.object(self.store,'workspace'),patch.object(self.store,'owned',return_value={'directory':str(self.root)}),patch.object(self.store,'results',return_value={'artifacts':[{'filename':'result.bin'}]}):
            with self.assertRaises(HTTPError) as missing_auth: urlopen(route)
            self.assertEqual(missing_auth.exception.code,401)
            request=Request(route,headers={'Authorization':'Bearer test-only-token-long','Origin':'http://localhost:5173'})
            with urlopen(request) as response:
                self.assertEqual(response.headers.get('Access-Control-Allow-Origin'),'*')
                self.assertEqual(response.read(),file.read_bytes())

    def test_public_abaqus_document_endpoints_keep_revisions_and_input_bytes(self):
        validation=self.prepare_open_abaqus()
        inspected=self.client.call('GET',f"/v1/validations/{validation['validation_id']}/inspect")
        self.assertIn('AMPLITUDE', inspected['keywords'])
        edited=self.client.call('POST',f"/v1/validations/{validation['validation_id']}/edit",dict(
            operations=[dict(action='replace',keyword='AMPLITUDE',text='*AMPLITUDE,NAME=RAMP\n0.,0.,2.,1.')]))
        self.assertNotEqual(edited['validation_id'],validation['validation_id'])
        status, raw, headers = self.client._request('GET',f"/v1/validations/{edited['validation_id']}/input")
        self.assertEqual(status,200)
        self.assertIn(b'2.,1.',raw)
        self.assertEqual(headers.get_content_type(),'text/plain')
    def test_object_ownership_and_protected_paths(self):
        uploaded=self.client.upload_model(PROBE_MODEL)
        self.client.register_workspace(self.root/'other')
        with self.assertRaisesRegex(RuntimeError,'当前工作目录'): self.client.validate_model(uploaded['file_id'],'test-abaqus')
        with self.assertRaisesRegex(RuntimeError,'产品'): self.client.register_workspace(self.root/'product')
    def test_hash_invalidates_changed_inputs(self):
        record=self.prepare();validation=self.store.data['validations'][record['validation_id']]
        (Path(validation['path'])/'model.inp').write_text('changed')
        with self.assertRaisesRegex(RuntimeError,'已修改'): self.client.submit(record['validation_id'],'key')
    def test_date_filter_matches_equivalent_timezones(self):
        record=self.prepare()
        with patch.object(self.store,'_launch'):
            job=self.client.submit(record['validation_id'],'dates')
        self.store.data['jobs'][job['job_id']]['created_at']='2026-10-05T16:00:00+00:00'
        for instant in ['2026-10-05T16:00:00.000Z','2026-10-06T00:00:00+08:00']:
            self.assertEqual(self.store.list_jobs({'since':[instant],'until':[instant]})['total'],1)
        with self.assertRaises(ValueError): self.store.list_jobs({'since':['bad date']})
    def test_submission_copies_verified_bytes_despite_source_edit(self):
        record=self.prepare(); validation=self.store.data['validations'][record['validation_id']]
        target=Path(validation['path'])/'model.inp'; expected=target.read_bytes()
        read=Path.read_bytes
        def changed(path):
            content=read(path)
            if path==target: path.write_text('edited after validation')
            return content
        with patch.object(self.store,'_launch'),patch.object(Path,'read_bytes',changed):
            job=self.client.submit(record['validation_id'],'race')
        snapshot=Path(self.store.data['jobs'][job['job_id']]['directory'])/'model.inp'
        self.assertEqual(snapshot.read_bytes(),expected)
    def test_solver_selection_is_enforced_on_submit(self):
        record=self.prepare()
        with self.assertRaisesRegex(RuntimeError,'另一求解器'):
            self.client.call('POST','/v1/jobs',dict(validation_id=record['validation_id'],installation_id='different',idempotency_key='key'))
    def test_idempotency_and_cancel_lifecycle(self):
        record=self.prepare()
        # Lifecycle unit test only; actual vendor execution is a separate HTTP acceptance.
        def wait_for_cancel(identity,cancel):
            cancel.wait(3)
            self.store.data['jobs'][identity]['status']='cancelled'
        with patch.object(self.store,'execute',side_effect=wait_for_cancel):
            first=self.client.submit(record['validation_id'],'same')
            second=self.client.submit(record['validation_id'],'same')
            self.assertEqual(first['job_id'],second['job_id'])
            self.client.call('POST',f"/v1/jobs/{first['job_id']}/cancel",{})
            self.assertEqual(self.client.wait(first['job_id'],3)['status'],'cancelled')
    def test_lightweight_history_metadata_retry_snapshot_and_ownership(self):
        record=self.prepare()
        with patch.object(self.store,'_launch'):
            first=self.client.submit(record['validation_id'],'history')
            self.store.data['jobs'][first['job_id']].update(status='failed',finished_at='2026-10-06T00:00:00Z')
            job_route='/v1/jobs/'+first['job_id']
            self.client.call('POST',job_route+'/metadata',dict(title='历史任务',archived=True))
            with patch('tianix_compute.store.read',side_effect=AssertionError('list must not load model or frames')):
                page=self.client.call('GET','/v1/jobs?archived=true&limit=1')
            self.assertEqual(page['total'],1)
            self.assertEqual(page['jobs'][0]['title'],'历史任务')
            detail=self.client.call('GET',job_route+'/detail')
            Path(detail['source_path']).write_text('{}')
            retry=self.client.call('POST',job_route+'/retry',dict(idempotency_key='new-attempt'))
            replay=self.client.call('POST',job_route+'/retry',dict(idempotency_key='new-attempt'))
            self.assertEqual(retry['job_id'],replay['job_id'])
            self.assertEqual(retry['parent_job_id'],first['job_id'])
            self.assertEqual(retry['timeout_seconds'],3600)
            self.assertEqual(retry['status'],'queued')
            self.client.register_workspace(self.root/'another-workspace')
            with self.assertRaisesRegex(RuntimeError,'当前工作目录'): self.client.call('GET',job_route+'/detail')
    def test_ready_state_has_model_and_restart_restores_installations(self):
        validation=self.prepare();state=self.client.state()
        self.assertEqual(state['validation_id'],validation['validation_id'])
        self.assertTrue(state['geometry']['geometry']['mesh_faces'])
        self.store.save()
        other=ComputeStore(self.root/'service','http://127.0.0.1:9','test-only-token-long')
        self.assertEqual(other.installation('test-abaqus')['status'],'ready');other.close()
    def test_unchanged_poll_does_not_reload_or_transfer_mesh(self):
        self.prepare();state=self.client.state()
        route='/v1/state?known_revision='+state['revision']
        with patch('tianix_compute.store.read',side_effect=AssertionError('unchanged mesh read')):
            self.assertEqual(self.client.call('GET',route),dict(revision=state['revision'],unchanged=True))
        self.prepare()
        updated=self.client.call('GET',route)
        self.assertNotEqual(updated['revision'],state['revision'])
        self.assertIn('geometry',updated)

if __name__=='__main__':unittest.main()
