"""Real bundled-Python tasks in private workspaces, no product GUI/processes."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from tianix_solver_mcp import project_python as runner
from tianix_solver_mcp import studio_mcp


ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def project(tmp_path, monkeypatch):
    runtime = ROOT / '.local/runtime'
    if not (runtime / 'python/python.exe').is_file():
        pytest.skip('Bundled product Python has not been prepared')
    monkeypatch.setenv('PARTICRAFT_RUNTIME_ROOT', str(runtime))
    workspace = tmp_path / '完整项目计算 中文路径'
    workspace.mkdir()
    return workspace


def finished(project, task_id, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = runner.task_result(project, task_id)
        if result['task']['status'] in runner.TERMINAL:
            return result
        time.sleep(.03)
    raise AssertionError('Private Python task did not finish: ' + task_id)


def test_complete_python_numpy_functions_files_and_no_inherited_credentials(project, monkeypatch):
    for key in ('OPENAI_API_KEY', 'DEEPSEEK_API_KEY', 'SOLVER_API_KEY', 'THIRD_PARTY_TOKEN',
                'ARBITRARY_SERVICE_SECRET', 'HTTPS_PROXY', 'PYTHONPATH'):
        monkeypatch.setenv(key, 'must-not-enter-project-task')
    source = '''
import json, os, subprocess, sys
from pathlib import Path
import numpy as np
def square_sum(n):
    return sum(x*x for x in range(n))
assert all(k not in os.environ for k in ('OPENAI_API_KEY', 'DEEPSEEK_API_KEY', 'SOLVER_API_KEY', 'THIRD_PARTY_TOKEN', 'ARBITRARY_SERVICE_SECRET', 'HTTPS_PROXY', 'PYTHONPATH'))
child = subprocess.check_output([sys.executable, '-c', "import os; print('OPENAI_API_KEY' in os.environ)"], text=True).strip()
Path('reports').mkdir()
Path('reports/计算结果.json').write_text(json.dumps(dict(total=int(np.arange(6).sum()), squares=square_sum(5), child_has_key=child, cwd=str(Path.cwd())),ensure_ascii=False),encoding='utf-8')
print('中文后台计算完成', square_sum(5))
'''
    first = runner.run_task(project, dict(source=source, title='数组和普通函数', wait_seconds=2))
    result = finished(project, first['task']['task_id'])
    assert result['ok'] and result['task']['status'] == 'completed'
    assert result['task']['exit_code'] == 0
    assert '中文后台计算完成 30' in result['task']['stdout_tail']
    assert not result['task']['stdout_truncated']
    data = json.loads((project / 'reports/计算结果.json').read_text(encoding='utf-8'))
    assert data == dict(total=15, squares=30, child_has_key='False', cwd=str(project))
    assert Path(result['task']['python']).resolve() == (ROOT / '.local/runtime/python/python.exe').resolve()
    assert Path(result['task']['snapshot_path']).read_text(encoding='utf-8') == source
    assert all(not key.startswith('_') for key in result['task'])
    assert result['task']['execution_seconds'] >= 0


def test_async_query_source_snapshot_and_authorized_external_material(project):
    materials = project.parent / '已授权共享材料'
    materials.mkdir()
    source_path = materials / '外部脚本.py'
    (materials / 'helper.py').write_text('VALUE = "共享模块"', encoding='utf-8')
    (materials / '输入.txt').write_text('已授权资料', encoding='utf-8')
    source_path.write_text('''import time
from pathlib import Path
from helper import VALUE
time.sleep(.6)
print('原始快照', VALUE, Path(__file__).with_name('输入.txt').read_text(encoding='utf-8'))
''', encoding='utf-8')
    started = time.monotonic()
    first = runner.run_task(project, dict(source_path=str(source_path), title='独立异步脚本', wait_seconds=0))
    assert time.monotonic() - started < 3
    assert first['task']['status'] in ('queued', 'running')
    source_path.write_text("raise RuntimeError('不应运行修改后的来源文件')", encoding='utf-8')
    result = finished(project, first['task']['task_id'])
    assert result['task']['status'] == 'completed'
    assert '原始快照 共享模块 已授权资料' in result['task']['stdout_tail']
    assert runner.task_result(project)['task']['task_id'] == first['task']['task_id']


@pytest.mark.parametrize('external', [False, True], ids=['inline-lf', 'external-utf8-bom-crlf'])
def test_frozen_source_sha_matches_actual_utf8_bytes_on_windows(project, external):
    source = "# 中文脚本与固定 LF 换行\nfrom pathlib import Path\nPath('哈希验收.txt').write_text('执行成功',encoding='utf-8')\nprint('中文源码字节校验通过')\n"
    original_path = project.parent / '已授权外部源码.py'
    original_bytes = b'\xef\xbb\xbf' + source.replace('\n', '\r\n').encode('utf-8')
    if external:
        original_path.write_bytes(original_bytes)
        args = dict(source_path=str(original_path), wait_seconds=2)
    else:
        args = dict(source=source, wait_seconds=2)
    first = runner.run_task(project, args)
    result = finished(project, first['task']['task_id'])
    task = result['task']
    assert task['status'] == 'completed', result
    frozen = Path(task['snapshot_path']).read_bytes()
    assert frozen == source.encode('utf-8')
    assert b'\r\n' not in frozen and not frozen.startswith(b'\xef\xbb\xbf')
    assert task['source_sha256'] == hashlib.sha256(frozen).hexdigest()
    assert (project / '哈希验收.txt').read_text(encoding='utf-8') == '执行成功'
    if external:
        assert original_path.read_bytes() == original_bytes, 'Authorized original must never be rewritten'
    else:
        assert Path(task['source_path']).read_bytes() == frozen


def test_failure_has_full_preserved_log_and_explicit_tail_truncation(project):
    source = "print('完整日志起点'); print('x' * 45000); raise RuntimeError('可诊断的运行失败')"
    first = runner.run_task(project, dict(source=source, title='日志异常', wait_seconds=2))
    result = finished(project, first['task']['task_id'])
    assert not result['ok'] and result['task']['status'] == 'failed'
    assert result['task']['exit_code'] == 1
    assert result['task']['stdout_truncated']
    assert 'RuntimeError: 可诊断的运行失败' in result['task']['stdout_tail']
    assert result['task']['log_bytes'] > runner.TAIL_BYTES
    assert '完整日志起点' in Path(result['task']['log_path']).read_text(encoding='utf-8')


def test_cancel_owns_child_tree_and_leaves_other_process_alive(project):
    flags = dict(creationflags=subprocess.CREATE_NO_WINDOW) if os.name == 'nt' else {}
    control = subprocess.Popen([str(runner._runtime_python()), '-c', 'import time; time.sleep(30)'],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, **flags)
    task_id = None
    try:
        source = '''import subprocess, sys, time
from pathlib import Path
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
Path('owned-child.pid').write_text(str(child.pid))
print('已启动子任务', flush=True)
while True:
    time.sleep(.05)
'''
        first = runner.run_task(project, dict(source=source, title='可取消子进程', wait_seconds=0))
        task_id = first['task']['task_id']
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and not (project / 'owned-child.pid').is_file():
            time.sleep(.03)
        assert (project / 'owned-child.pid').is_file()
        child_pid = int((project / 'owned-child.pid').read_text())
        assert runner._identity(child_pid) is not None
        cancelled = runner.cancel_task(project, task_id)
        assert cancelled['task']['cancel_requested']
        result = finished(project, task_id)
        assert result['task']['status'] == 'cancelled'
        deadline = time.monotonic() + 3
        while runner._identity(child_pid) and time.monotonic() < deadline:
            time.sleep(.03)
        assert runner._identity(child_pid) is None
        assert control.poll() is None, 'Cancelling a task must not terminate another Python process'
        assert Path(result['task']['snapshot_path']).exists()
        assert Path(result['task']['log_path']).exists()
    finally:
        if task_id:
            pending = runner.task_result(project, task_id)
            if pending['task']['status'] not in runner.TERMINAL:
                runner.cancel_task(project, task_id)
                finished(project, task_id)
        if control.poll() is None:
            control.kill()
        control.wait(timeout=5)


def test_cancel_before_script_start_is_observed_without_pid_kill(project):
    first = runner.run_task(project, dict(source="import time; time.sleep(1); open('not-finished.txt','w').write('done')", wait_seconds=0))
    task_id = first['task']['task_id']
    runner.cancel_task(project, task_id)
    result = finished(project, task_id)
    assert result['task']['status'] == 'cancelled'
    assert not (project / 'not-finished.txt').exists()


@pytest.mark.skipif(os.name != 'nt', reason='Actual Windows blocking native call')
def test_cancel_interrupts_long_native_call_without_waiting_for_python_trace(project):
    source = '''import ctypes
from pathlib import Path
Path('entered-native-call.txt').write_text('started')
ctypes.WinDLL('kernel32').Sleep(30000)
Path('native-call-completed.txt').write_text('unexpected')
'''
    result = runner.run_task(project, dict(source=source, wait_seconds=0))
    task_id = result['task']['task_id']
    deadline = time.monotonic() + 8
    while not (project / 'entered-native-call.txt').exists() and time.monotonic() < deadline:
        time.sleep(.02)
    assert (project / 'entered-native-call.txt').exists()
    started = time.monotonic()
    runner.cancel_task(project, task_id)
    result = finished(project, task_id)
    assert time.monotonic() - started < 3
    assert result['task']['status'] == 'cancelled'
    assert not (project / 'native-call-completed.txt').exists()


def test_worker_survives_calling_process_exit(project):
    source_root = ROOT / 'packages/solver-mcp/src'
    command = "import sys,json; from pathlib import Path; sys.path.insert(0,sys.argv[1]); from tianix_solver_mcp import project_python; print(json.dumps(project_python.run_task(Path(sys.argv[2]),dict(source=\"import time; time.sleep(.7); print('caller-exited-success')\",wait_seconds=0))))"
    flags = dict(creationflags=subprocess.CREATE_NO_WINDOW) if os.name == 'nt' else {}
    caller = subprocess.run([str(runner._runtime_python()), '-c', command, str(source_root), str(project)],
                            env=os.environ.copy(), capture_output=True, text=True,
                            encoding='utf-8', timeout=10, **flags)
    assert caller.returncode == 0, caller.stderr
    first = json.loads(caller.stdout)
    result = finished(project, first['task']['task_id'])
    assert result['task']['status'] == 'completed'
    assert 'caller-exited-success' in result['task']['stdout_tail']


def test_cancel_rejects_reused_or_changed_process_identity(project):
    task_id = 'python-' + uuid4().hex
    directory = runner._base(project) / 'tasks' / task_id
    directory.mkdir(parents=True)
    current = runner._identity(os.getpid())
    assert current
    fake = dict(current, created=current['created'] + 1)
    runner._write(directory / 'task.json', dict(task_id=task_id, status='running',
                  log_path=str(directory / 'stdout.log'), _worker=fake, _token=uuid4().hex))
    with pytest.raises(ValueError, match='身份已变化'):
        runner.cancel_task(project, task_id)
    assert not (directory / 'cancel.json').exists()
    assert runner._identity(os.getpid()) == current


@pytest.mark.parametrize('args', [dict(), dict(source='pass', source_path='both.py'),
                                dict(source=42), dict(source='this is invalid python')])
def test_invalid_source_is_not_launched(project, args):
    with pytest.raises((ValueError, SyntaxError)):
        runner.run_task(project, args)
    assert not (runner._base(project) / 'tasks').exists()


def test_empty_python_is_valid_and_no_time_quota_is_attached(project):
    result = runner.run_task(project, dict(source='', wait_seconds=1))
    result = finished(project, result['task']['task_id'])
    assert result['task']['status'] == 'completed'
    assert result['task']['stdout_tail'] == ''


@pytest.fixture
def mcp_conversations(project):
    result = []
    for name in ('对话甲', '对话乙'):
        directory = project / 'conversations' / name
        directory.mkdir(parents=True)
        session = 'python-mcp-test-' + name
        (directory / 'conversation.json').write_text(json.dumps(dict(
            sessionId=session, project=dict(rootPath=str(project))), ensure_ascii=False), encoding='utf-8')
        # A pending semi-automatic MPM workflow must not block independent
        # data processing, and it must not become an HTTP precondition.
        (directory / '.mpm-studio').mkdir()
        (directory / '.mpm-studio/workflow.json').write_text(json.dumps(dict(
            mode='guided', pending=dict(stage='geometry'), solver=dict(adapter='mpm'))), encoding='utf-8')
        result.append((directory, {'agent-working-dir': str(directory), 'agent-session-id': session}))
    return result


class OfflineSolver:
    workspace_id = 'unchanged-solver-workspace'

    def __init__(self):
        self.registrations = []

    def register_workspace(self, root):
        self.registrations.append(root)
        raise RuntimeError('TEST_SOLVER_OFFLINE')


def mcp_adapter():
    adapter = studio_mcp.StudioAdapter.__new__(studio_mcp.StudioAdapter)
    adapter.client = OfflineSolver()
    adapter.metadata = {}
    adapter._failed_tool_calls = {}
    adapter._failed_tool_families = {}
    adapter.workflow = lambda *_args, **_kwargs: pytest.fail('Project Python must not enter solver workflow')
    adapter.checkpoint = lambda *_args, **_kwargs: pytest.fail('Project Python must not enter a simulation checkpoint')
    return adapter


def mcp_messages(monkeypatch, adapter, requests):
    pending = iter(requests)
    replies = []
    monkeypatch.setattr(studio_mcp, 'StudioAdapter', lambda: adapter)
    monkeypatch.setattr(studio_mcp.shared, '_read_message', lambda _stream: next(pending, None))
    monkeypatch.setattr(studio_mcp.shared, '_reply', lambda identity, result=None, error=None:
                        replies.append(dict(id=identity, result=result, error=error)))
    monkeypatch.setattr(studio_mcp.sys, 'stdin', SimpleNamespace(buffer=None))
    studio_mcp.main()
    return replies


def mcp_call(name, args, metadata, identity=1):
    return dict(id=identity, method='tools/call', params=dict(name=name, arguments=args, _meta=metadata))


def offline_integration(monkeypatch, adapter):
    """MPM2 owns registration; local tools must not skip its next request."""
    registrations = []
    adapter.workflow = lambda *_args, **_kwargs: {'solver': {'adapter': 'mpm'}}
    def client(root):
        registrations.append(root)
        raise RuntimeError('TEST_SOLVER_OFFLINE')
    monkeypatch.setattr(studio_mcp.integration_tools, '_client', client)
    return registrations


def test_mcp_discovery_exposes_complete_python_without_model_controlled_root(project, monkeypatch):
    adapter = mcp_adapter()
    replies = mcp_messages(monkeypatch, adapter, [dict(id=1, method='tools/list')])
    advertised = replies[0]['result']['tools']
    for name in ('run_project_python', 'get_project_python_task', 'cancel_project_python_task'):
        matches = [item for item in advertised if item['name'] == name]
        assert len(matches) == 1
        properties = matches[0]['inputSchema']['properties']
        assert not {'root', 'directory', 'working_directory', 'permissions', 'allowed_imports'} & properties.keys()
        assert matches[0]['inputSchema']['additionalProperties'] is False
    run = next(item for item in advertised if item['name'] == 'run_project_python')
    assert {'source', 'source_path'} <= run['inputSchema']['properties'].keys()
    assert not {'source', 'source_path'} & set(run['inputSchema']['required'])
    assert run['inputSchema']['properties']['wait_seconds']['maximum'] == 30
    assert '文件沙箱' in run['description']
    assert 'run_project_script' not in {item['name'] for item in advertised}
    assert not adapter.client.registrations


def test_mcp_real_run_query_uses_authenticated_conversation_without_solver(project, mcp_conversations, monkeypatch):
    adapter = mcp_adapter()
    directory, metadata = mcp_conversations[0]
    monkeypatch.setenv('PARTICRAFT_STUDIO_SESSION_ID', metadata['agent-session-id'])
    monkeypatch.setenv('MPM_CONVERSATION_DIR', str(directory))
    monkeypatch.setenv('OPENAI_API_KEY', 'mcp-secret-must-not-escape')
    monkeypatch.setenv('SOLVER_API_KEY', 'mcp-secret-must-not-escape')
    previous_root = studio_mcp.shared._project_root()
    source = "import os; from pathlib import Path; assert 'OPENAI_API_KEY' not in os.environ and 'SOLVER_API_KEY' not in os.environ; Path('mcp-created.txt').write_text('后台完整Python'); print('mcp-python-success')"
    replies = mcp_messages(monkeypatch, adapter, [mcp_call('run_project_python',
                            dict(source=source, title='MCP真实完整脚本', wait_seconds=2,
                                 directory=str(mcp_conversations[1][0])), metadata)])
    result = replies[0]['result']['structuredContent']
    assert not replies[0]['result']['isError'], result
    task_id = result['task']['task_id']
    finished(directory, task_id)
    queried = mcp_messages(monkeypatch, adapter, [mcp_call('get_project_python_task', dict(task_id=task_id), metadata)])
    task = queried[0]['result']['structuredContent']['task']
    assert task['status'] == 'completed' and 'mcp-python-success' in task['stdout_tail']
    assert task['working_directory'] == str(directory)
    assert (directory / 'mcp-created.txt').read_text(encoding='utf-8') == '后台完整Python'
    assert not (project / 'mcp-created.txt').exists()
    assert 'mcp-secret-must-not-escape' not in json.dumps(replies + queried)
    assert not adapter.client.registrations
    assert studio_mcp.shared._project_root() == previous_root
    assert adapter.client.workspace_id == 'unchanged-solver-workspace'


def test_mcp_cross_conversation_task_cannot_be_queried_or_cancelled(project, mcp_conversations, monkeypatch):
    adapter = mcp_adapter()
    directory, metadata = mcp_conversations[0]
    monkeypatch.setenv('PARTICRAFT_STUDIO_SESSION_ID', metadata['agent-session-id'])
    monkeypatch.setenv('MPM_CONVERSATION_DIR', str(directory))
    first = mcp_messages(monkeypatch, adapter, [mcp_call('run_project_python',
                         dict(source="print('owned by A')", wait_seconds=2), metadata)])
    task_id = first[0]['result']['structuredContent']['task']['task_id']
    owned = finished(directory, task_id)
    other, other_metadata = mcp_conversations[1]
    monkeypatch.setenv('PARTICRAFT_STUDIO_SESSION_ID', other_metadata['agent-session-id'])
    monkeypatch.setenv('MPM_CONVERSATION_DIR', str(other))
    replies = mcp_messages(monkeypatch, adapter, [
        mcp_call('get_project_python_task', dict(task_id=task_id), other_metadata, 1),
        mcp_call('cancel_project_python_task', dict(task_id=task_id), other_metadata, 2),
    ])
    for reply in replies:
        result = reply['result']['structuredContent']
        assert reply['result']['isError']
        assert result['error_type'] == 'ValueError' and '当前对话' in result['summary']
        assert result.get('status') != 'retry_blocked'
    assert runner.task_result(directory, task_id)['task']['status'] == owned['task']['status']
    assert not (other / '.particraft/python/tasks' / task_id).exists()
    assert not adapter.client.registrations


def _step_volume(path):
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.STEPControl import STEPControl_Reader

    reader = STEPControl_Reader()
    assert reader.ReadFile(str(path)) == 1 and reader.TransferRoots() > 0
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(reader.OneShape(), props, True)
    return props.Mass()


def test_mcp_python_delivery_keeps_only_each_tasks_step_revision(mcp_conversations, monkeypatch):
    pytest.importorskip('particraft_cad')
    pytest.importorskip('OCP')
    directory, metadata = mcp_conversations[0]
    monkeypatch.setenv('PARTICRAFT_STUDIO_SESSION_ID', metadata['agent-session-id'])
    monkeypatch.setenv('MPM_CONVERSATION_DIR', str(directory))
    adapter = mcp_adapter()

    def call(name, args):
        reply = mcp_messages(monkeypatch, adapter, [mcp_call(name, args, metadata)])[0]['result']
        assert not reply['isError'], reply
        return reply['structuredContent']

    # This task's entire execution window overlaps both CAD publications.
    observer = call('run_project_python', dict(wait_seconds=0, source="""
from pathlib import Path
import time
deadline = time.monotonic() + 30
while not Path('.particraft/release-observer').exists():
    assert time.monotonic() < deadline
    time.sleep(.05)
Path('conversation.json').touch()
Path('reports/.private').mkdir(parents=True)
Path('reports/.private/internal.txt').write_text('private')
Path('reports/summary.txt').write_text('ordinary deliverable')
"""))

    def publish(width):
        reply = call('run_project_python', dict(wait_seconds=0, source=f"""
from particraft_cad.sdk import box, publish_parts
publish_parts([('box', box({width}, 5, 5))], name='same-name')
"""))
        task_id = reply['task']['task_id']
        finished(directory, task_id)
        result = call('get_project_python_task', dict(task_id=task_id))
        assert result['task']['status'] == 'completed', result
        return task_id, result['deliverable_files']

    try:
        old_id, old_files = publish(5)
        _, new_files = publish(15)
    finally:
        (directory / '.particraft/release-observer').touch()
    observer_id = observer['task']['task_id']
    finished(directory, observer_id)
    assert [item['path'] for item in call('get_project_python_task', dict(task_id=observer_id))['deliverable_files']] == [
        'reports/summary.txt',
    ]
    assert call('get_project_python_task', dict(task_id=old_id))['deliverable_files'] == old_files
    assert len(old_files) == len(new_files) == 1
    old_path, new_path = (Path(files[0]['path']) for files in (old_files, new_files))
    assert old_path == Path('models/.revisions/same-name-r1.step')
    assert new_path == Path('models/.revisions/same-name-r2.step')
    assert old_path != new_path
    assert _step_volume(directory / old_path) == pytest.approx(125)
    assert _step_volume(directory / new_path) == pytest.approx(375)
    assert _step_volume(directory / 'models/same-name.step') == pytest.approx(375)


def test_mcp_step_write_error_returns_generated_operation_for_replay(mcp_conversations, monkeypatch):
    pytest.importorskip('particraft_cad')
    pytest.importorskip('OCP')
    directory, metadata = mcp_conversations[0]
    adapter = mcp_adapter()
    args = dict(depth_mm=20, width_mm=16, thickness_mm=5, hole_radius_mm=2)
    tool = 'create_precision_cad_plate'
    blocked = directory / 'models'
    blocked.touch()
    first = mcp_messages(monkeypatch, adapter, [mcp_call(tool, args, metadata)])[0]['result']
    assert not first['isError'], first
    failed = first['structuredContent']
    document = failed['document']
    error = failed['export_error']
    assert error['code'] == 'exchange_failed' and error['message']
    assert str(UUID(error['operation_id'])) == error['operation_id']
    assert error['document_id'] == document['id']
    assert error['revision'] == document['revision'] == 1
    assert 'deliverable_files' not in failed

    blocked.unlink()
    retries = mcp_messages(monkeypatch, adapter, [
        mcp_call(tool, {**args, 'operation_id': error['operation_id']}, metadata, 1),
        mcp_call('list_precision_cad_documents', {}, metadata, 2),
    ])
    retried = retries[0]['result']['structuredContent']
    assert retried['document']['id'] == document['id'] and retried['document']['revision'] == 1
    assert 'export_error' not in retried
    path = retried['deliverable_files'][0]['path']
    assert path == retried['export_path'] == 'models/.revisions/三维板件-r1.step'
    assert retried['deliverable_files'][0]['name'] == '三维板件-r1.step'
    assert _step_volume(directory / path) > 0
    docs = retries[1]['result']['structuredContent']['documents']
    assert [(doc['id'], doc['revision']) for doc in docs] == [(document['id'], 1)]


def test_mcp_cancel_dispatches_to_own_background_task_not_native_ui(project, mcp_conversations, monkeypatch):
    adapter = mcp_adapter()
    directory, metadata = mcp_conversations[0]
    monkeypatch.setenv('PARTICRAFT_STUDIO_SESSION_ID', metadata['agent-session-id'])
    monkeypatch.setenv('MPM_CONVERSATION_DIR', str(directory))
    monkeypatch.setattr(studio_mcp.native_geometry, 'cancel_task',
                        lambda *_args: pytest.fail('Background cancellation must never target the native CAD process'))
    first = mcp_messages(monkeypatch, adapter, [mcp_call('run_project_python',
                         dict(source='import time; time.sleep(30)', wait_seconds=0), metadata)])
    task_id = first[0]['result']['structuredContent']['task']['task_id']
    replies = mcp_messages(monkeypatch, adapter, [mcp_call('cancel_project_python_task', dict(task_id=task_id), metadata)])
    assert replies[0]['result']['structuredContent']['task']['cancel_requested']
    assert finished(directory, task_id)['task']['status'] == 'cancelled'
    queried = mcp_messages(monkeypatch, adapter, [mcp_call('get_project_python_task', dict(task_id=task_id), metadata)])
    assert queried[0]['result']['structuredContent']['task']['status'] == 'cancelled'
    assert not adapter.client.registrations


def test_mcp_manifest_session_and_root_binding_still_required(project, mcp_conversations, monkeypatch):
    adapter = mcp_adapter()
    directory, metadata = mcp_conversations[0]
    bad_session = dict(metadata, **{'agent-session-id': 'different-session'})
    missing = project / 'conversations/没有绑定'
    missing.mkdir()
    other, other_metadata = mcp_conversations[1]
    (other / 'conversation.json').write_text(json.dumps(dict(
        sessionId=other_metadata['agent-session-id'], project=dict(rootPath=str(project / 'wrong-project')))), encoding='utf-8')
    replies = mcp_messages(monkeypatch, adapter, [
        mcp_call('run_project_python', dict(source="open('unauthorized.txt','w').write('no')"), bad_session, 1),
        mcp_call('run_project_python', dict(source='pass'), dict(metadata, **{'agent-working-dir': str(missing)}), 2),
        mcp_call('run_project_python', dict(source='pass'), other_metadata, 3),
    ])
    assert all(reply['result']['isError'] for reply in replies)
    assert '不匹配' in replies[0]['result']['structuredContent']['summary']
    assert '独立工作目录' in replies[1]['result']['structuredContent']['summary']
    assert '不属于项目' in replies[2]['result']['structuredContent']['summary']
    assert not (directory / '.particraft/python').exists()
    assert not (directory / 'unauthorized.txt').exists()
    assert not adapter.client.registrations


def test_mcp_solver_tools_still_register_their_own_workspace(project, mcp_conversations, monkeypatch):
    adapter = mcp_adapter()
    registrations = offline_integration(monkeypatch, adapter)
    directory, metadata = mcp_conversations[0]
    monkeypatch.setenv('PARTICRAFT_STUDIO_SESSION_ID', metadata['agent-session-id'])
    monkeypatch.setenv('MPM_CONVERSATION_DIR', str(directory))
    replies = mcp_messages(monkeypatch, adapter, [mcp_call('run_project_python', dict(source='pass', wait_seconds=2), metadata, 1),
                                               mcp_call('get_job_status', {}, metadata, 2),
                                               mcp_call('get_solver_capabilities', {}, metadata, 3)])
    assert not replies[0]['result']['isError']
    assert replies[1]['result']['isError']
    assert '请引用已有公共作业ID' in replies[1]['result']['structuredContent']['summary']
    assert replies[2]['result']['isError']
    assert 'TEST_SOLVER_OFFLINE' in replies[2]['result']['structuredContent']['summary']
    assert registrations == [directory] and not adapter.client.registrations


def test_real_bundled_mcp_stdio_keeps_script_output_out_of_protocol(project, mcp_conversations):
    directory, metadata = mcp_conversations[0]
    requests = [dict(id=1, method='initialize'), dict(id=2, method='tools/list'),
                mcp_call('run_project_python', dict(source="from pathlib import Path; print('script output belongs in its log'); Path('wire-output.txt').write_text('协议隔离成功',encoding='utf-8')",
                                                    wait_seconds=2), metadata, 3)]
    command = "import sys; sys.path.insert(0,sys.argv[1]); from tianix_solver_mcp.studio_mcp import main; main()"
    flags = dict(creationflags=subprocess.CREATE_NO_WINDOW) if os.name == 'nt' else {}
    process = subprocess.run([str(runner._runtime_python()), '-u', '-c', command,
                              str(ROOT / 'packages/solver-mcp/src')],
                             input=''.join(json.dumps(item, ensure_ascii=False) + '\n' for item in requests),
                             env=dict(os.environ, SOLVER_API_URL='http://127.0.0.1:1',
                                      OPENAI_API_KEY='wire-credential-must-not-escape', PYTHONUTF8='1',
                                      PARTICRAFT_STUDIO_SESSION_ID=metadata['agent-session-id'],
                                      MPM_CONVERSATION_DIR=str(directory)),
                             capture_output=True, text=True, encoding='utf-8', timeout=15, **flags)
    assert process.returncode == 0, process.stderr
    replies = [json.loads(line) for line in process.stdout.splitlines()]
    assert [item['id'] for item in replies] == [1, 2, 3]
    assert 'run_project_python' in {item['name'] for item in replies[1]['result']['tools']}
    result = replies[2]['result']['structuredContent']
    assert not replies[2]['result']['isError'], result
    assert result['task']['status'] == 'completed'
    assert 'script output belongs in its log' in result['task']['stdout_tail']
    assert 'wire-credential-must-not-escape' not in process.stdout
    assert (directory / 'wire-output.txt').read_text(encoding='utf-8') == '协议隔离成功'


NATIVE_MCP_CASES = [
    ('get_geometry_environment', 'environment', {}),
    ('run_native_geometry', 'run_task', dict(source='pass', provider='native', detail='full')),
    ('get_geometry_task', 'task_result', dict(task_id='cad-' + 'a' * 32, detail='full')),
    ('cancel_geometry_task', 'cancel_task', dict(task_id='cad-' + 'a' * 32)),
]


@pytest.mark.parametrize('tool,method,args', NATIVE_MCP_CASES)
def test_native_mcp_tools_work_with_offline_solver_and_authenticated_root(project, mcp_conversations, monkeypatch, tool, method, args):
    adapter = mcp_adapter()
    directory, metadata = mcp_conversations[0]
    called = []
    receipt = dict(ok=True, summary='离线原生工具已分发', native_diagnostic='source-owned-fixture')
    monkeypatch.setattr(studio_mcp.native_geometry, method,
                        lambda *received: (called.append(received), receipt)[1])
    replies = mcp_messages(monkeypatch, adapter, [mcp_call(tool, args, metadata)])
    assert not replies[0]['result']['isError'], replies[0]
    assert replies[0]['result']['structuredContent'] == receipt
    assert len(called) == 1 and called[0][0] == directory
    if method == 'run_task':
        assert called[0][1] == args
    elif method != 'environment':
        assert called[0][1] == args['task_id']
    assert adapter._current_tool is None
    assert not adapter.client.registrations


@pytest.mark.parametrize('tool,method,args', NATIVE_MCP_CASES)
def test_native_mcp_offline_exemption_preserves_session_binding(project, mcp_conversations, monkeypatch, tool, method, args):
    adapter = mcp_adapter()
    directory, metadata = mcp_conversations[0]
    monkeypatch.setattr(studio_mcp.native_geometry, method,
                        lambda *_args: pytest.fail('Invalid conversation must not dispatch to native CAD'))
    replies = mcp_messages(monkeypatch, adapter, [mcp_call(tool, args,
                           dict(metadata, **{'agent-session-id': 'wrong-session'}))])
    result = replies[0]['result']['structuredContent']
    assert replies[0]['result']['isError']
    assert result['error_type'] == 'ValueError' and '不匹配' in result['summary']
    assert not (directory / '.particraft/geometry').exists()
    assert adapter._current_tool is None
    assert not adapter.client.registrations


def test_native_mcp_offline_exemption_does_not_change_following_solver_call(project, mcp_conversations, monkeypatch):
    adapter = mcp_adapter()
    registrations = offline_integration(monkeypatch, adapter)
    directory, metadata = mcp_conversations[0]
    monkeypatch.setattr(studio_mcp.native_geometry, 'environment',
                        lambda actual_root: dict(ok=actual_root == directory, summary='原生环境'))
    replies = mcp_messages(monkeypatch, adapter, [mcp_call('get_geometry_environment', {}, metadata, 1),
                                               mcp_call('get_job_status', {}, metadata, 2),
                                               mcp_call('get_solver_capabilities', {}, metadata, 3)])
    assert not replies[0]['result']['isError']
    assert replies[1]['result']['isError']
    assert '请引用已有公共作业ID' in replies[1]['result']['structuredContent']['summary']
    assert replies[2]['result']['isError']
    assert 'TEST_SOLVER_OFFLINE' in replies[2]['result']['structuredContent']['summary']
    assert registrations == [directory] and not adapter.client.registrations


@pytest.mark.parametrize('kind,native', [('model', True), ('model', False), ('result', False)])
def test_current_view_capture_does_not_register_an_offline_solver(project, mcp_conversations, monkeypatch, kind, native):
    adapter = mcp_adapter()
    directory, metadata = mcp_conversations[0]
    called = []
    receipt = dict(ok=True, summary='当前真实视图', capture_origin='native' if native else 'desktop')
    monkeypatch.setattr(studio_mcp.native_geometry, 'task_result',
                        lambda root: dict(document={'revision': 7} if native else None))
    monkeypatch.setattr(studio_mcp.native_geometry, 'capture_view',
                        lambda root, **_kwargs: (called.append(('native', root)), receipt)[1])
    adapter.workflow = lambda: {'intentRevision': 4}
    adapter.capture_view = lambda args: (called.append(('desktop', args['kind'])), receipt)[1]
    replies = mcp_messages(monkeypatch, adapter, [mcp_call('capture_view', {'kind': kind}, metadata)])
    assert not replies[0]['result']['isError'], replies[0]
    assert replies[0]['result']['structuredContent'] == receipt
    assert called == [('native', directory)] if native else called == [('desktop', kind)]
    assert adapter.client.registrations == []
    assert adapter._current_tool is None


def test_workflow_read_works_offline_and_keeps_current_desktop_state(project, mcp_conversations, monkeypatch):
    adapter = mcp_adapter()
    directory, metadata = mcp_conversations[0]
    desktop = {'intentRevision': 17, 'mode': 'automatic', 'pending': None,
               'solver': {'adapter': 'mpm'}, 'selectedReferences': [{'actual_name': 'TerrainSolid001'}]}
    adapter.workflow = lambda: desktop
    replies = mcp_messages(monkeypatch, adapter, [mcp_call('get_workflow', {}, metadata)])
    result = replies[0]['result']['structuredContent']
    assert not replies[0]['result']['isError']
    assert all(result[key] == value for key, value in desktop.items())
    assert adapter.client.registrations == []


@pytest.mark.parametrize('tool', ['capture_view', 'get_workflow'])
def test_local_view_offline_exemption_still_rejects_wrong_session(project, mcp_conversations, monkeypatch, tool):
    adapter = mcp_adapter()
    directory, metadata = mcp_conversations[0]
    adapter.workflow = lambda: pytest.fail('Invalid session cannot access the desktop state')
    monkeypatch.setattr(studio_mcp.native_geometry, 'task_result',
                        lambda root: pytest.fail('Invalid session cannot access native state'))
    replies = mcp_messages(monkeypatch, adapter, [mcp_call(tool, {'kind': 'model'} if tool == 'capture_view' else {},
                            dict(metadata, **{'agent-session-id': 'wrong-session'}))])
    result = replies[0]['result']['structuredContent']
    assert replies[0]['result']['isError']
    assert result['error_type'] == 'ValueError' and '不匹配' in result['summary']
    assert adapter.client.registrations == []


def _visible_top_level_windows(pids):
    """Read Win32 top-level visibility only; never activate/close a window."""
    import ctypes
    from ctypes import wintypes
    if os.name != 'nt':
        return []
    owned = set(map(int, pids))
    user = ctypes.WinDLL('user32', use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    user.EnumWindows.restype = wintypes.BOOL
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.GetWindowThreadProcessId.restype = wintypes.DWORD
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    user.IsWindowVisible.restype = wintypes.BOOL
    user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    found = []
    @callback_type
    def inspect_window(handle, unused):
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(handle, ctypes.byref(pid))
        if pid.value in owned and user.IsWindowVisible(handle):
            title, kind = ctypes.create_unicode_buffer(1024), ctypes.create_unicode_buffer(256)
            user.GetWindowTextW(handle, title, len(title))
            user.GetClassNameW(handle, kind, len(kind))
            found.append(dict(pid=pid.value, hwnd=int(handle), title=title.value, window_class=kind.value))
        return True
    assert user.EnumWindows(inspect_window, 0), ctypes.get_last_error()
    return found


def test_precision_cad_schema_optional_operation_id_and_independent_fast_path(tmp_path, monkeypatch):
    from tianix_solver_mcp import precision_cad

    create_tool = next(tool for tool in precision_cad.TOOL_DEFINITIONS if tool[0] == 'create_precision_cad_model')
    schema = create_tool[2]
    assert 'operation_id' not in schema['required']
    feature_props = schema['properties']['features']['items']['properties']
    assert {'width_mm', 'depth_mm', 'height_mm', 'points_mm', 'profile', 'instances', 'material', 'phase'} <= feature_props.keys()

    captured = {}

    def fake_run(command, input, **_kwargs):
        captured['payload'] = json.loads(input)
        return SimpleNamespace(
            returncode=0,
            stderr='',
            stdout=json.dumps({
                'ok': True,
                'result': {
                    'document': {'id': '11111111-1111-4111-8111-111111111111', 'revision': 1},
                    'measurements': {'volume_mm3': 1000},
                    'mesh': {'face_ids': ['f1']},
                },
            }),
        )

    monkeypatch.setattr(precision_cad, 'available', lambda: True)
    monkeypatch.setattr(precision_cad.subprocess, 'run', fake_run)
    res = precision_cad.invoke(tmp_path, 'create_precision_cad_model', {
        'features': [{'id': 'b1', 'kind': 'box', 'width_mm': 10, 'depth_mm': 10, 'height_mm': 10}],
    })
    assert res['ok'] is True
    assert captured['payload']['operation_id']

    dist = tmp_path / 'particraft-distribution.json'
    dist.write_text(json.dumps({'included': ['precision_cad']}), encoding='utf-8')
    monkeypatch.setenv('PARTICRAFT_RUNTIME_ROOT', str(tmp_path))
    adapter = mcp_adapter()
    replies = mcp_messages(monkeypatch, adapter, [dict(id=1, method='tools/list')])
    advertised = {item['name']: item for item in replies[0]['result']['tools']}
    assert advertised['run_project_python']['inputSchema']['properties']['wait_seconds']['default'] == 15
    assert 'publish_parts' in advertised['run_project_python']['description']
    for retired in (
        'create_abaqus_input',
        'create_fem_model',
        'edit_abaqus_input',
        'check_abaqus_input',
        'inspect_abaqus_input',
        'inspect_cad_semantics',
        'import_geometry',
        'create_heightfield_solid',
    ):
        assert retired not in advertised
    for kept in (
        'create_precision_cad_model',
        'import_precision_cad_geometry',
        'export_precision_cad_geometry',
        'validate_solver_input',
        'show_solver_result',
        'configure_compute_environment',
        'configure_gpu_rendering',
    ):
        assert kept in advertised


def test_step_revision_name_validation_and_legacy_uuid_backward_compat(tmp_path):
    valid_names = [
        'fb063472-b534-4e48-9541-22556d6b45fa-r4.step',
        '货船船体-水域-r1.step',
        'same-2-r1.step',
        '三维板件-r12.step',
        'Main-Frame-r2.step',
    ]
    for name in valid_names:
        assert runner._is_step_revision_name(name), name

    invalid_names = [
        '',
        '../escape-r1.step',
        'sub/file-r1.step',
        'sub\\file-r1.step',
        'bad..name-r1.step',
        'C:drive-r1.step',
        '.hidden-r1.step',
        'ctrl\x01-r1.step',
        'CON-r1.step',
        'CON .a-r1.step',
        'NUL-r1.step',
        'NUL   .v2-r1.step',
        'COM1.foo-r1.step',
        'COM¹-r1.step',
        'COM¹.foo-r1.step',
        'LPT²-r1.step',
        'LPT² .a-r1.step',
        'LPT³-r1.step',
        'LPT9-r1.step',
        'a.!.b',
        'a.@.b',
        'a..b-r1.step',
        'missing-rev.step',
        'zero-r0.step',
        '-r1.step',
        'trailing--r1.step',
    ]
    for name in invalid_names:
        assert not runner._is_step_revision_name(name), name

    # Legacy <uuid>-r1.step receipt must remain recognized by _task_step_deliveries.
    root = tmp_path.resolve()
    task_dir = root / '.particraft/python/tasks/python-legacy'
    receipts = task_dir / 'step-deliverables'
    versions = root / 'models/.revisions'
    receipts.mkdir(parents=True)
    versions.mkdir(parents=True)
    legacy_name = f'{uuid4()}-r1.step'
    (versions / legacy_name).write_bytes(b'ISO-10303-21;\nEND-ISO-10303-21;\n')
    (receipts / legacy_name).write_bytes(b'')
    # Suspicious receipt names must be ignored.
    (receipts / '.dot-r1.step').write_bytes(b'')
    (receipts / 'not-a-revision.step').write_bytes(b'')

    deliveries = runner._task_step_deliveries(root, task_dir)
    assert len(deliveries) == 1
    assert deliveries[0]['name'] == legacy_name
    assert deliveries[0]['path'] == f'models/.revisions/{legacy_name}'


def test_mcp_python_chinese_semantic_parts_and_disambiguation_deliverables(mcp_conversations, monkeypatch):
    pytest.importorskip('particraft_cad')
    pytest.importorskip('OCP')
    directory, metadata = mcp_conversations[0]
    monkeypatch.setenv('PARTICRAFT_STUDIO_SESSION_ID', metadata['agent-session-id'])
    monkeypatch.setenv('MPM_CONVERSATION_DIR', str(directory))
    adapter = mcp_adapter()

    def call(name, args):
        reply = mcp_messages(monkeypatch, adapter, [mcp_call(name, args, metadata)])[0]['result']
        assert not reply['isError'], reply
        return reply['structuredContent']

    def run_cad(source):
        reply = call('run_project_python', dict(wait_seconds=0, source=source))
        task_id = reply['task']['task_id']
        finished(directory, task_id)
        result = call('get_project_python_task', dict(task_id=task_id))
        assert result['task']['status'] == 'completed', result
        return result['deliverable_files']

    chinese_files = run_cad("""
from particraft_cad.sdk import Scene, box
s = Scene()
s.add('part_1', box(20, 10, 5), label='货船船体')
s.add('part_2', box(30, 15, 4, origin=(0, 0, -4)), label='水域')
s.publish()
""")
    assert [f['path'] for f in chinese_files] == ['models/.revisions/货船船体-水域-r1.step']
    assert chinese_files[0]['name'] == '货船船体-水域-r1.step'
    assert (directory / 'models/货船船体-水域.step').is_file()

    first_same = run_cad("""
from particraft_cad.sdk import box, publish_parts
publish_parts([('box', box(5, 5, 5))], name='same.step')
""")
    second_same = run_cad("""
from particraft_cad.sdk import box, publish_parts
publish_parts([('box', box(15, 5, 5))], name='same')
""")
    assert [f['path'] for f in first_same] == ['models/.revisions/same-r1.step']
    assert [f['path'] for f in second_same] == ['models/.revisions/same-2-r1.step']
    assert _step_volume(directory / first_same[0]['path']) == pytest.approx(125)
    assert _step_volume(directory / second_same[0]['path']) == pytest.approx(375)
    assert _step_volume(directory / 'models/same.step') == pytest.approx(375)

