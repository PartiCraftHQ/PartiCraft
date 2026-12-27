"""Test pure capture ownership checks without loading Qt, GDI, or the app."""
import ast
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import ctypes
from ctypes import wintypes
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, patch
import time
import traceback


SOURCE = Path(__file__).resolve().parents[1] / 'qa/capture-native-geometry-ui.py'
tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in ('provider_path', 'verify_shared_context')]
namespace = {'Path': Path, 'hashlib': hashlib, 'json': json}
exec(compile(ast.Module(body=functions, type_ignores=[]), str(SOURCE), 'exec'), namespace)


def capture_namespace(user):
    wanted = {'CaptureVerificationError', 'hit_test_native_region', 'verify_hit_test',
              'save_capture_failure', 'capture_product_window'}
    nodes = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in wanted]
    values = dict(Path=Path, hashlib=hashlib, json=json, ctypes=ctypes, w=wintypes, time=time, traceback=traceback, user=user)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SOURCE), 'exec'), values)
    return values


class FakeWindows:
    """Window relationship fixture only; no native API or desktop is queried."""
    def __init__(self, hits):
        self.hits = iter(hits)
        self.parents = {21:20, 20:10, 10:30, 30:40, 40:0, 99:30, 77:40}
        self.pids = {21:100, 20:100, 10:100, 30:100, 40:200, 99:100, 77:900}
        self.points = []
    def WindowFromPoint(self, point):
        self.points.append((point.x,point.y))
        return next(self.hits)
    def GetWindowThreadProcessId(self, hwnd, pointer):
        pointer._obj.value = self.pids.get(hwnd,0)
        return 1 if hwnd in self.pids else 0
    def GetAncestor(self, hwnd, flag):
        assert flag == 1
        return self.parents.get(hwnd,0)
    def IsChild(self, target, hwnd):
        seen=set()
        while hwnd and hwnd not in seen:
            seen.add(hwnd);hwnd=self.parents.get(hwnd,0)
            if hwnd==target:return True
        return False


def receipt():
    return dict(native_window='10', native_pid=100, parent='40', bounds=(0,0,1000,800),
        native_bounds=(20,10,980,790), request_id='one', document_revision=4,
        shape_fingerprints={'real-doc':{'shape.brp':'preserved'}}, runtime_id='runtime-one',
        context_generation=2, active_directory='same-chat')


class CaptureContextTests(unittest.TestCase):
    def test_dynamic_provider_and_shared_generation_reject_another_conversation(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            directory = repo / 'conversation-a'
            current = directory / '.particraft/geometry/current.json'
            current.parent.mkdir(parents=True)
            current.write_text(json.dumps({'provider': 'custom/native'}), encoding='utf-8')
            self.assertTrue(namespace['provider_path'](directory).name.startswith('custom_native-'))
            shared = repo / '.local/data/native-geometry/native-0123456789abcdef'
            shared.mkdir(parents=True)
            engine = dict(runtime_base=str(shared), runtime_id='runtime-one', provider='native', pid=123,
                          native_window='456', context_generation=2, active_directory=str(directory))
            target = shared / 'engine.json'
            target.write_text(json.dumps(engine), encoding='utf-8')
            verify = namespace['verify_shared_context']
            self.assertEqual(verify(directory, repo, engine)['context_generation'], 2)
            target.write_text(json.dumps({**engine, 'active_directory': str(repo / 'conversation-b')}), encoding='utf-8')
            with self.assertRaisesRegex(AssertionError, 'another conversation'):
                verify(directory, repo, engine)
            target.write_text(json.dumps({**engine, 'context_generation': 3}), encoding='utf-8')
            with self.assertRaisesRegex(AssertionError, 'generation changed'):
                verify(directory, repo, engine)

    def test_hit_samples_accept_real_target_or_native_child_without_fixed_qt_hwnd(self):
        user=FakeWindows([10,20,21]*3);ns=capture_namespace(user)
        value=ns['hit_test_native_region'](receipt())
        self.assertTrue(value['passed'])
        self.assertEqual(len(value['points']),9)
        self.assertEqual(value['sample_bounds'],[20,10,980,790])
        self.assertEqual(value['points'][2]['parent_chain'],[
            {'window':'21','pid':100},{'window':'20','pid':100},{'window':'10','pid':100}])
        self.assertTrue(all(20<x<980 and 10<y<790 for x,y in user.points))

    def test_same_pid_sibling_other_pid_and_missing_hit_are_rejected(self):
        for hit in [99,77,0]:
            with self.subTest(hit=hit):
                ns=capture_namespace(FakeWindows([hit]*9))
                self.assertFalse(ns['hit_test_native_region'](receipt())['passed'])

    def test_other_pid_child_does_not_pass_by_ancestry_alone(self):
        user=FakeWindows([21]*9);user.pids[21]=900
        ns=capture_namespace(user);value=ns['hit_test_native_region'](receipt())
        self.assertFalse(value['passed'])
        self.assertTrue(value['points'][0]['native_descendant'])

    def test_before_occlusion_prevents_any_screen_pixel_read(self):
        ns=capture_namespace(FakeWindows([77]*9))
        ns['product_window']=Mock(return_value=receipt())
        ns['_screen_region']=Mock(side_effect=AssertionError('No unverified screen read'))
        with self.assertRaises(ns['CaptureVerificationError']) as raised:
            ns['capture_product_window'](Path('chat'),Path('repo'))
        ns['_screen_region'].assert_not_called()
        self.assertFalse(raised.exception.evidence['ok'])
        self.assertFalse(raised.exception.evidence['hit_tests']['before']['passed'])

    def test_after_occlusion_rejects_pixels_and_keeps_both_probe_metadata(self):
        ns=capture_namespace(FakeWindows([21]*9+[77]*9))
        ns['product_window']=Mock(return_value=receipt())
        image=SimpleNamespace(tobytes=lambda:b'captured but not returned or saved')
        ns['_screen_region']=Mock(return_value=image)
        with self.assertRaises(ns['CaptureVerificationError']) as raised:
            ns['capture_product_window'](Path('chat'),Path('repo'))
        ns['_screen_region'].assert_called_once_with(receipt()['bounds'])
        probes=raised.exception.evidence['hit_tests']
        self.assertTrue(probes['before']['passed'])
        self.assertFalse(probes['after']['passed'])
        self.assertNotIn('pixel_sha256',raised.exception.evidence)

    def test_success_checks_both_sides_and_keeps_existing_geometry_guard(self):
        ns=capture_namespace(FakeWindows([21]*9+[20]*9))
        ns['product_window']=Mock(side_effect=[receipt(),receipt()])
        image=SimpleNamespace(tobytes=lambda:b'real-pixel-fixture')
        ns['_screen_region']=Mock(return_value=image)
        returned,evidence=ns['capture_product_window'](Path('chat'),Path('repo'))
        self.assertIs(returned,image)
        self.assertTrue(evidence['sampled_hit_tests_passed'])
        self.assertEqual(set(evidence['hit_tests']),{'before','after'})
        self.assertEqual(evidence['pixel_sha256'],hashlib.sha256(b'real-pixel-fixture').hexdigest())
        # Even identical point ownership cannot waive a revision change.
        ns=capture_namespace(FakeWindows([21]*18))
        ns['product_window']=Mock(side_effect=[receipt(),dict(receipt(),document_revision=5)])
        ns['_screen_region']=Mock(return_value=image)
        with self.assertRaisesRegex(AssertionError,'Geometry changed'):
            ns['capture_product_window'](Path('chat'),Path('repo'))

    def test_nonintersecting_native_rect_cannot_pass_with_no_points(self):
        ns=capture_namespace(FakeWindows([]))
        value=ns['hit_test_native_region'](dict(receipt(),native_bounds=(2000,2000,2100,2100)))
        self.assertFalse(value['passed']);self.assertEqual(value['points'],[])

    def test_product_context_image_still_checks_native_interior_on_both_sides(self):
        user=FakeWindows([21]*18)
        def client_rect(hwnd,pointer):
            self.assertEqual(hwnd,40)
            pointer._obj.left=pointer._obj.top=0
            pointer._obj.right=1600;pointer._obj.bottom=1000
            return True
        def to_screen(hwnd,pointer):
            self.assertEqual(hwnd,40)
            pointer._obj.x=pointer._obj.y=-100
            return True
        user.GetClientRect=client_rect;user.ClientToScreen=to_screen
        ns=capture_namespace(user)
        ns['product_window']=Mock(side_effect=[receipt(),receipt()])
        ns['_screen_region']=Mock(return_value=SimpleNamespace(tobytes=lambda:b'product-context-pixels'))
        _,evidence=ns['capture_product_window'](Path('chat'),Path('repo'),product_context=True)
        ns['_screen_region'].assert_called_once_with((-100,-100,1500,900))
        self.assertEqual(len(user.points),18)
        self.assertTrue(all(20<x<980 and 10<y<790 for x,y in user.points))
        self.assertEqual(evidence['product_client_bounds'],(-100,-100,1500,900))
        self.assertTrue(evidence['sampled_hit_tests_passed'])

    def test_failed_metadata_is_saved_without_pixels_or_overwriting_previous_rejection(self):
        ns=capture_namespace(FakeWindows([77]*9))
        evidence=receipt()
        with self.assertRaises(ns['CaptureVerificationError']) as raised:
            ns['verify_hit_test'](evidence,'before')
        with tempfile.TemporaryDirectory() as folder:
            output=Path(folder)/'native.png'
            first=ns['save_capture_failure'](output,raised.exception)
            original=first.read_bytes()
            self.assertFalse(output.exists())
            saved=json.loads(original)
            self.assertFalse(saved['ok'])
            self.assertEqual(saved['hit_tests']['before']['points'][0]['hit_pid'],900)
            second=ns['save_capture_failure'](output,raised.exception)
            self.assertNotEqual(first,second);self.assertEqual(first.read_bytes(),original)
            self.assertEqual(raised.exception.evidence_path,str(second))

    def test_even_legacy_empty_assertion_has_nonempty_error_and_source_location(self):
        ns=capture_namespace(FakeWindows([]))
        with tempfile.TemporaryDirectory() as folder:
            try:
                raise AssertionError()
            except AssertionError as error:
                target=ns['save_capture_failure'](Path(folder)/'native.png',error)
                value=json.loads(target.read_text(encoding='utf-8'))
                self.assertEqual(value['error'],'AssertionError')
                self.assertEqual(value['reason'],'capture_verification_failed')
                self.assertEqual(value['failure_frames'][-1]['function'], 'test_even_legacy_empty_assertion_has_nonempty_error_and_source_location')
                self.assertEqual(error.evidence,value)

    def test_capture_helper_has_no_bare_assertions_with_empty_error_messages(self):
        self.assertEqual([node.lineno for node in ast.walk(tree) if isinstance(node,ast.Assert) and node.msg is None], [])

    def test_diagnostic_wrapper_preserves_occlusion_failure_evidence(self):
        script=Path(__file__).with_name('diagnostic-native.py')
        node=next(x for x in ast.parse(script.read_text(encoding='utf-8')).body if isinstance(x,ast.FunctionDef) and x.name=='main')
        ns=capture_namespace(FakeWindows([]))
        failure=ns['CaptureVerificationError']('occluded after',dict(hit_tests={'after':{'passed':False}}))
        with tempfile.TemporaryDirectory() as folder:
            repo=Path(folder);provider=repo/'provider';provider.mkdir()
            (provider/'engine.json').write_text(json.dumps(dict(pid=100)),encoding='utf-8')
            output=repo/'evidence/native.png'
            pixels=SimpleNamespace(provider_path=lambda _:provider,
                capture_product_window=Mock(side_effect=failure),save_capture_failure=ns['save_capture_failure'])
            identity=dict(created_token='owned-creation',executable='verified-native-executable')
            import argparse,io,os
            values=dict(argparse=argparse,json=json,Path=Path,REPO=repo,
                load_file=lambda *_:pixels,identities=lambda *_:{'100':identity},os=os,
                sys=SimpleNamespace(stdin=io.StringIO(json.dumps(dict(directory=str(repo/'chat'),output=str(output),processIdentity=identity,electronPid=200)))))
            exec(compile(ast.Module(body=[node],type_ignores=[]),str(script),'exec'),values)
            with patch('sys.argv',['diagnostic-native.py','capture']):
                with self.assertRaises(ns['CaptureVerificationError']):values['main']()
            pixels.capture_product_window.assert_called_once_with(repo/'chat',repo,focus=False,expected_parent_pid=200)
            self.assertTrue(Path(failure.evidence_path).is_file())
            self.assertFalse(output.exists())


class ReadinessWindows:
    """No screen or OS operations: model only the verified HWND state boundary."""
    def __init__(self, *, ready=False, deny_focus=False):
        self.parents = {10:30, 30:40, 40:0}
        self.pids = {10:100, 30:100, 40:200, 77:900}
        self.threads = {10:501, 30:501, 40:502, 77:503}
        self.foreground = 40 if ready else 77
        self.minimized = not ready
        self.visible = ready
        self.deny_focus = deny_focus
        self.calls = []
    def GetParent(self, handle): return self.parents.get(handle, 0)
    def GetWindowTextW(self, handle, text, _size): text.value = 'PartiCraft'
    def GetForegroundWindow(self): return self.foreground
    def GetWindowThreadProcessId(self, handle, pointer):
        if pointer is not None: pointer._obj.value = self.pids.get(handle, 0)
        return self.threads.get(handle, 0)
    def GetAncestor(self, handle, flag):
        assert flag == 3
        return 40 if handle in (10, 30, 40) else handle
    def IsIconic(self, handle): return self.minimized if handle == 40 else False
    def IsWindowVisible(self, _handle): return self.visible
    def AttachThreadInput(self, *args): self.calls.append(('attach', args)); return True
    def ShowWindow(self, handle, mode):
        self.calls.append(('restore', handle, mode)); self.minimized = False; return False
    def BringWindowToTop(self, handle): self.calls.append(('top', handle)); return True
    def SetForegroundWindow(self, handle):
        self.calls.append(('focus', handle))
        if not self.deny_focus: self.foreground = handle
        return not self.deny_focus
    def GetWindowRect(self, handle, pointer):
        values = (0, 0, 1000, 800) if handle == 40 else (20, 10, 980, 790)
        pointer._obj.left, pointer._obj.top, pointer._obj.right, pointer._obj.bottom = values
        return True


def readiness_fixture(folder, *, ready=False, deny_focus=False, on_sleep=None):
    repo = Path(folder)
    base = repo / 'provider'
    base.mkdir()
    engine = dict(pid=100, native_window='10', host_window='30', hosting_mode='native-container')
    request = dict(request_id='one', parent='40', visible=True)
    ack = dict(request_id='one', parent='40', native_window='10', host_window='30',
               native_parent='30', host_parent='40', hosting_mode='native-container', hosted=ready, visible=ready)
    def write(name, value):
        (base / name).write_text(json.dumps(value), encoding='utf-8')
    write('engine.json', engine); write('host.json', request); write('host-ack.json', ack)
    write('document.json', dict(revision=4, documents=[]))
    user = ReadinessWindows(ready=ready, deny_focus=deny_focus)
    state = dict(clock=0., sleeps=0)
    def sleep(seconds):
        state['clock'] += seconds; state['sleeps'] += 1
        if on_sleep is not None:
            on_sleep(state, request, ack, user)
        else:
            ack.update(hosted=True, visible=True); user.visible = True
        write('host.json', request); write('host-ack.json', ack)
    def identity(handle):
        exe = repo / ('node_modules/electron/dist/electron.exe' if handle == 40 else '.local/runtime/native/bin/particraft-native.exe')
        return user.pids[handle], user.threads[handle], exe.resolve()
    values = dict(Path=Path, json=json, ctypes=ctypes, w=wintypes, hashlib=hashlib, user=user,
                  kernel=SimpleNamespace(GetCurrentThreadId=lambda: 999),
                  time=SimpleNamespace(monotonic=lambda:state['clock'], sleep=sleep),
                  provider_path=lambda _:base, process_identity=identity,
                  verify_shared_context=lambda *_:dict(runtime_id='runtime-one', context_generation=2, active_directory='same-chat'))
    wanted = {'product_window', 'CaptureVerificationError'}
    nodes = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in wanted]
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SOURCE), 'exec'), values)
    return repo, base, values, state, user, request, ack


class CaptureReadinessTests(unittest.TestCase):
    @staticmethod
    def detach_host_after_focus(user, parent=0):
        original=user.SetForegroundWindow
        def focus(handle):
            result=original(handle)
            user.parents[30]=parent
            return result
        user.SetForegroundWindow=focus

    def test_focus_waits_through_hidden_same_request_owner_detach_until_strict_ready_chain(self):
        def transition(state, request, ack, user):
            if state['sleeps'] >= 2:
                user.parents[30]=40;user.visible=True;ack.update(hosted=True,visible=True)
        with tempfile.TemporaryDirectory() as folder:
            repo, _, ns, state, user, _, _=readiness_fixture(folder,on_sleep=transition)
            self.detach_host_after_focus(user)
            value=ns['product_window'](repo/'chat',repo,focus=True,expected_parent_pid=200)
            self.assertEqual(value['host_reattach_wait']['observations'],2)
            self.assertGreaterEqual(state['sleeps'],2)
            self.assertEqual(value['host_parent'],'40')
            self.assertTrue(value['host_readiness']['hosted'])
            self.assertTrue(value['verified_product_foreground'])

    def test_owner_detach_that_never_recovers_times_out_without_accepting_ready_pixels(self):
        with tempfile.TemporaryDirectory() as folder:
            repo, _, ns, state, user, _, _=readiness_fixture(folder,on_sleep=lambda *_:None)
            self.detach_host_after_focus(user)
            with self.assertRaises(ns['CaptureVerificationError']) as raised:
                ns['product_window'](repo/'chat',repo,focus=True,expected_parent_pid=200)
            self.assertEqual(raised.exception.evidence['reason'],'native_host_reattach_pending')
            self.assertGreaterEqual(state['clock'],2.)
            self.assertEqual(raised.exception.evidence['host_parent'],'0')

    def test_nonzero_wrong_owner_during_restore_is_rejected_without_wait(self):
        with tempfile.TemporaryDirectory() as folder:
            repo, _, ns, state, user, _, _=readiness_fixture(folder)
            self.detach_host_after_focus(user,parent=77)
            with self.assertRaises(ns['CaptureVerificationError']) as raised:
                ns['product_window'](repo/'chat',repo,focus=True,expected_parent_pid=200)
            self.assertEqual(raised.exception.evidence['reason'],'host_owner_changed')
            self.assertEqual(state['sleeps'],0)

    def test_ready_ack_cannot_waive_detached_owner_even_if_the_window_is_visible(self):
        with tempfile.TemporaryDirectory() as folder:
            repo,base,ns,state,user,_,ack=readiness_fixture(folder)
            ack.update(hosted=True,visible=True)
            (base/'host-ack.json').write_text(json.dumps(ack),encoding='utf-8')
            self.detach_host_after_focus(user);user.visible=True
            with self.assertRaises(ns['CaptureVerificationError']) as raised:
                ns['product_window'](repo/'chat',repo,focus=True,expected_parent_pid=200)
            self.assertEqual(raised.exception.evidence['reason'],'host_owner_changed')
            self.assertEqual(state['sleeps'],0)

    def test_focus_waits_when_native_is_visible_before_the_same_owner_is_reattached(self):
        def transition(state, request, ack, user):
            if state['sleeps'] >= 2:
                user.parents[30]=40;ack['hosted']=True
        with tempfile.TemporaryDirectory() as folder:
            repo,base,ns,state,user,_,ack=readiness_fixture(folder,on_sleep=transition)
            ack.update(hosted=False,visible=True)
            (base/'host-ack.json').write_text(json.dumps(ack),encoding='utf-8')
            self.detach_host_after_focus(user);user.visible=True
            value=ns['product_window'](repo/'chat',repo,focus=True,expected_parent_pid=200)
            self.assertGreaterEqual(state['sleeps'],2)
            self.assertEqual(value['host_parent'],'40')
            self.assertTrue(value['host_readiness']['hosted'])
            self.assertTrue(value['host_readiness']['native_visible'])

    def test_new_request_native_parent_or_process_cannot_use_detach_wait(self):
        for change in ('request','native_parent','host_pid'):
            with self.subTest(change=change),tempfile.TemporaryDirectory() as folder:
                repo,base,ns,state,user,request,ack=readiness_fixture(folder)
                original=user.SetForegroundWindow
                def transition(handle):
                    result=original(handle);user.parents[30]=0
                    if change=='request':
                        request['request_id']='two';ack['request_id']='two'
                        (base/'host.json').write_text(json.dumps(request),encoding='utf-8')
                        (base/'host-ack.json').write_text(json.dumps(ack),encoding='utf-8')
                    elif change=='native_parent':user.parents[10]=0
                    else:user.pids[30]=900
                    return result
                user.SetForegroundWindow=transition
                with self.assertRaises(ns['CaptureVerificationError']) as raised:
                    ns['product_window'](repo/'chat',repo,focus=True,expected_parent_pid=200)
                self.assertEqual(raised.exception.evidence['reason'],dict(request='host_owner_changed',native_parent='native_parent_changed',host_pid='host_process_changed')[change])
                self.assertEqual(state['sleeps'],0)

    def test_detached_owner_context_change_remains_immediate_refusal(self):
        def transition(state, request, ack, user):pass
        with tempfile.TemporaryDirectory() as folder:
            repo,_,ns,state,user,_,_=readiness_fixture(folder,on_sleep=transition)
            self.detach_host_after_focus(user)
            def context(*_):
                assert state['sleeps']==0,'Native context generation changed'
                return {}
            ns['verify_shared_context']=context
            with self.assertRaisesRegex(AssertionError,'generation changed'):
                ns['product_window'](repo/'chat',repo,focus=True,expected_parent_pid=200)
            self.assertEqual(state['sleeps'],1)

    def test_early_wrong_owner_is_structured_and_never_activates_the_product(self):
        with tempfile.TemporaryDirectory() as folder:
            repo, _, ns, _, user, _, _ = readiness_fixture(folder)
            user.parents[30]=77
            with self.assertRaises(ns['CaptureVerificationError']) as raised:
                ns['product_window'](repo/'chat',repo,focus=True,expected_parent_pid=200)
            value=raised.exception.evidence
            self.assertEqual(value['reason'],'host_owner_mismatch')
            self.assertEqual(value['stage'],'native-window-identity')
            self.assertEqual(value['host_parent'],'77')
            self.assertFalse(value['verified_ownership_chain'])
            self.assertEqual(user.calls,[])

    def test_early_native_executable_mismatch_is_visible_without_weakening_identity(self):
        with tempfile.TemporaryDirectory() as folder:
            repo, _, ns, _, user, _, _ = readiness_fixture(folder)
            real_identity=ns['process_identity']
            ns['process_identity']=lambda h: (100,501,repo/'wrong-native.exe') if h==10 else real_identity(h)
            with self.assertRaises(ns['CaptureVerificationError']) as raised:
                ns['product_window'](repo/'chat',repo,focus=True,expected_parent_pid=200)
            value=raised.exception.evidence
            self.assertEqual(value['reason'],'native_executable_mismatch')
            self.assertTrue(value['native_executable'].endswith('wrong-native.exe'))
            self.assertEqual(user.calls,[])

    def test_focus_restores_verified_owner_before_waiting_for_visible_ack(self):
        with tempfile.TemporaryDirectory() as folder:
            repo, _, ns, state, user, _, _ = readiness_fixture(folder)
            value = ns['product_window'](repo/'chat', repo, focus=True, expected_parent_pid=200)
            self.assertIn(('restore', 40, 9), user.calls)
            self.assertGreater(state['sleeps'], 0)
            self.assertTrue(value['verified_product_foreground'])
            self.assertTrue(value['host_readiness']['hosted'])
            self.assertEqual(value['request_id'], 'one')

    def test_no_focus_keeps_refusal_and_records_the_actual_unready_ack(self):
        with tempfile.TemporaryDirectory() as folder:
            repo, _, ns, state, user, _, _ = readiness_fixture(folder)
            with self.assertRaises(ns['CaptureVerificationError']) as raised:
                ns['product_window'](repo/'chat', repo, expected_parent_pid=200)
            self.assertEqual(raised.exception.evidence['reason'], 'native_host_not_ready')
            self.assertFalse(raised.exception.evidence['host_readiness']['hosted'])
            self.assertEqual(user.calls, []); self.assertEqual(state['sleeps'], 0)

    def test_focus_waits_for_the_first_ack_after_verifying_owner(self):
        with tempfile.TemporaryDirectory() as folder:
            repo, base, ns, state, _, _, _ = readiness_fixture(folder)
            (base/'host-ack.json').unlink()
            value = ns['product_window'](repo/'chat', repo, focus=True, expected_parent_pid=200)
            self.assertEqual(value['request_id'], 'one')
            self.assertGreater(state['sleeps'], 0)

    def test_expected_desktop_pid_mismatch_cannot_focus_any_window(self):
        with tempfile.TemporaryDirectory() as folder:
            repo, _, ns, _, user, _, _ = readiness_fixture(folder)
            with self.assertRaisesRegex(ns['CaptureVerificationError'], 'different desktop session'):
                ns['product_window'](repo/'chat', repo, focus=True, expected_parent_pid=201)
            self.assertEqual(user.calls, [])

    def test_foreground_denial_is_not_accepted_and_preserves_api_and_hwnd_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            repo, _, ns, _, user, _, _ = readiness_fixture(folder, deny_focus=True)
            with self.assertRaises(ns['CaptureVerificationError']) as raised:
                ns['product_window'](repo/'chat', repo, focus=True, expected_parent_pid=200)
            value = raised.exception.evidence
            self.assertEqual(value['reason'], 'product_not_foreground')
            self.assertFalse(value['focus']['set_foreground_return'])
            self.assertEqual(value['foreground'], dict(window='77', root_owner='77', pid=900))
            self.assertEqual(len([call for call in user.calls if call[0]=='focus']), 1)

    def test_wait_accepts_only_the_latest_matching_request_ack_pair(self):
        def transition(state, request, ack, user):
            request['request_id'] = 'two'
            if state['sleeps'] > 1: ack.update(request_id='two', hosted=True, visible=True); user.visible=True
        with tempfile.TemporaryDirectory() as folder:
            repo, _, ns, state, _, _, _ = readiness_fixture(folder, on_sleep=transition)
            value = ns['product_window'](repo/'chat', repo, focus=True, expected_parent_pid=200)
            self.assertEqual(value['request_id'], 'two')
            self.assertGreaterEqual(state['sleeps'], 2)

    def test_context_change_during_readiness_wait_still_rejects(self):
        with tempfile.TemporaryDirectory() as folder:
            repo, _, ns, state, _, _, _ = readiness_fixture(folder)
            def verify(*_):
                assert state['sleeps'] == 0, 'Shared native viewport belongs to another conversation'
                return {}
            ns['verify_shared_context'] = verify
            with self.assertRaisesRegex(AssertionError, 'another conversation'):
                ns['product_window'](repo/'chat', repo, focus=True, expected_parent_pid=200)

    def test_wrong_ack_native_handle_is_rejected_even_with_correct_real_chain(self):
        with tempfile.TemporaryDirectory() as folder:
            repo, base, ns, _, _, _, ack = readiness_fixture(folder, ready=True)
            ack['native_window'] = '99'
            (base/'host-ack.json').write_text(json.dumps(ack),encoding='utf-8')
            with self.assertRaises(ns['CaptureVerificationError']) as raised:
                ns['product_window'](repo/'chat', repo, expected_parent_pid=200)
            self.assertEqual(raised.exception.evidence['reason'], 'native_host_identity_changed')

    def test_unrelated_ack_heartbeat_metadata_is_not_an_identity_change(self):
        with tempfile.TemporaryDirectory() as folder:
            repo, base, ns, _, _, _, ack = readiness_fixture(folder, ready=True)
            ack['geometry_sync'] = dict(events=100, moves=50)
            (base/'host-ack.json').write_text(json.dumps(ack),encoding='utf-8')
            self.assertEqual(ns['product_window'](repo/'chat', repo, expected_parent_pid=200)['request_id'], 'one')


if __name__ == '__main__':
    unittest.main()
