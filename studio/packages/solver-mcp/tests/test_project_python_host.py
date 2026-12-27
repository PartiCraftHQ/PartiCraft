"""Shutdown ownership checks on isolated receipts; no process or model launch."""
import io
import json
import os
from pathlib import Path
import subprocess

import pytest

from tianix_solver_mcp import project_python as runner


@pytest.fixture
def host(tmp_path, monkeypatch):
    project = tmp_path / '项目中文'
    project.mkdir()
    identities = {
        100: dict(pid=100, executable='C:/product/agent/tianix-agent.exe', created=10),
        200: dict(pid=200, executable='C:/product/python/python.exe', created=20),
        300: dict(pid=300, executable='C:/product/python/python.exe', created=30),
        400: dict(pid=400, executable='C:/other/agent/tianix-agent.exe', created=10),
        500: dict(pid=500, executable='C:/other/python/python.exe', created=20),
        600: dict(pid=600, executable='C:/other/python/python.exe', created=30),
    }
    parents = {300: 200, 200: 100, 100: 1, 600: 500, 500: 400, 400: 1}
    snapshot = []

    def process_parents():
        snapshot.append(True)
        return dict(parents)

    monkeypatch.setattr(runner, '_identity', lambda pid, **_kwargs: identities.get(pid))
    monkeypatch.setattr(runner, '_process_parents', process_parents)
    # Every path in this suite is metadata only; launching code is forbidden.
    monkeypatch.setattr(runner.subprocess, 'Popen', lambda *_args, **_kwargs: pytest.fail('No process launch'))

    def task(root=None, *, worker=300, status='running', number=1):
        root = (root or project).resolve()
        root.mkdir(parents=True, exist_ok=True)
        task_id = 'python-' + format(number, '032x')
        directory = runner._base(root) / 'tasks' / task_id
        record = dict(task_id=task_id, title='真实后台离散计算', status=status,
                      log_path=str(directory / 'stdout.log'), _token='private-task-token')
        if worker is not None:
            record['_worker'] = dict(identities[worker])
            record['pid'] = worker
        runner._write(directory / 'task.json', record)
        return root, task_id, directory, record

    return dict(project=project, identities=identities, parents=parents, snapshot=snapshot, task=task)


def test_lists_only_live_owned_supervisors_and_no_private_or_log_data(host, monkeypatch):
    root, task_id, directory, _ = host['task']()
    (directory / 'stdout.log').write_text('private execution output', encoding='utf-8')
    host['task'](worker=600, number=2)
    host['task'](status='completed', number=3)
    inspected = []
    actual_result = runner.task_result

    def task_result(*args):
        inspected.append(args)
        return actual_result(*args)

    monkeypatch.setattr(runner, 'task_result', task_result)
    result = runner.list_owned_tasks([100], [str(root)])
    assert result == dict(tasks=[dict(root=str(root), task_id=task_id,
                                     title='真实后台离散计算', status='running')])
    assert len(host['snapshot']) == 1
    assert len(inspected) == 1, 'Only owned tasks pass through existing receipt/log validation'
    assert 'private' not in json.dumps(result)


def test_scans_direct_root_and_only_one_conversation_layer_with_deduplication(host):
    project = host['project']
    direct = host['task'](number=1)
    child = host['task'](project / 'conversations/对话甲', number=2)
    host['task'](project / 'conversations/对话甲/conversations/不扫描', number=3)
    host['task'](project / 'unrelated/deep', number=4)
    result = runner.list_owned_tasks([100, 100], [str(project), str(child[0]), str(project)])
    assert {(task['root'], task['task_id']) for task in result['tasks']} == {
        (str(direct[0]), direct[1]), (str(child[0]), child[1])}
    assert len(host['snapshot']) == 1


def test_dead_or_reused_supervisor_is_terminal_not_fake_running(host):
    root, task_id, directory, _ = host['task']()
    host['identities'].pop(300)
    assert runner.list_owned_tasks([100], [str(root)]) == {'tasks': []}
    stored = runner._read(directory / 'task.json')
    assert stored['status'] == 'failed'
    assert '已停止' in stored['error']
    assert runner.task_result(root, task_id)['task']['status'] == 'failed'


def test_changed_supervisor_identity_is_rejected_before_any_cancel(host):
    root, _, directory, _ = host['task']()
    host['identities'][300] = dict(host['identities'][300], created=31)
    assert runner._host_tasks(dict(owners=[100], roots=[str(root)], action='cancel')) == {'tasks': []}
    assert runner._read(directory / 'task.json')['status'] == 'failed'
    assert not (directory / 'cancel.json').exists()


@pytest.mark.parametrize('process', [100, 200])
def test_reused_live_ancestor_pid_does_not_make_old_worker_owned(host, process):
    root, _, directory, _ = host['task']()
    host['identities'][process] = dict(host['identities'][process], created=99)
    assert runner.list_owned_tasks([100], [str(root)]) == {'tasks': []}
    assert runner._read(directory / 'task.json')['status'] == 'running'
    assert not (directory / 'cancel.json').exists()


def test_parent_cycle_and_dead_owner_cannot_claim_a_task(host):
    root, _, _, _ = host['task']()
    host['parents'][200] = 300
    assert runner.list_owned_tasks([100], [str(root)]) == {'tasks': []}
    host['identities'].pop(100)
    host['snapshot'].clear()
    assert runner.list_owned_tasks([100], [str(root)]) == {'tasks': []}
    assert host['snapshot'] == []


def test_unidentified_queued_is_unknown_only_at_explicit_working_root(host):
    root, task_id, _, _ = host['task'](status='queued', worker=None)
    conversation = host['task'](root / 'conversations/对话待启动', status='queued', worker=None, number=2)
    result = runner.list_owned_tasks([100], [str(root)])
    assert [(task['task_id'], task['status']) for task in result['tasks']] == [(task_id, 'unknown')]
    expanded = runner.list_owned_tasks([100], [str(root), str(conversation[0])])
    assert {task['task_id'] for task in expanded['tasks']} == {task_id, conversation[1]}
    assert all(task['status'] == 'unknown' for task in expanded['tasks'])
    assert runner.list_owned_tasks([], [str(root)]) == {'tasks': []}


def test_cancel_calls_existing_token_request_only_for_freshly_verified_owned_tasks(host, monkeypatch):
    root, task_id, directory, _ = host['task']()
    foreign = host['task'](worker=600, number=2)
    real_cancel = runner.cancel_task
    cancelled = []

    def cancel(root, identity):
        cancelled.append((root, identity))
        return real_cancel(root, identity)

    monkeypatch.setattr(runner, 'cancel_task', cancel)
    selected = [{'root': str(root), 'task_id': task_id},
                {'root': str(root), 'task_id': task_id},
                {'root': str(foreign[0]), 'task_id': foreign[1]}]
    result = runner._host_tasks(dict(owners=[100], roots=[str(root)], action='cancel', tasks=selected))
    assert cancelled == [(root, task_id)]
    assert runner._read(directory / 'cancel.json')['token'] == 'private-task-token'
    assert not (foreign[2] / 'cancel.json').exists()
    assert result['tasks'][0]['status'] == 'running', 'A request is not confirmed termination'


def test_cancel_unknown_or_failed_cancellation_is_not_success(host, monkeypatch):
    root, task_id, directory, _ = host['task'](status='queued', worker=None)
    with pytest.raises(ValueError, match='归属未确认'):
        runner._host_tasks(dict(owners=[100], roots=[str(root)], action='cancel'))
    assert not (directory / 'cancel.json').exists()
    runner._write(directory / 'task.json', dict(runner._read(directory / 'task.json'),
                                              _worker=host['identities'][300], status='running'))
    monkeypatch.setattr(runner, 'cancel_task', lambda *_args: (_ for _ in ()).throw(OSError('fixture cancellation failure')))
    with pytest.raises(OSError, match='cancellation failure'):
        runner._host_tasks(dict(owners=[100], roots=[str(root)], action='cancel'))


def test_host_cli_emits_compact_json_and_failure_nonzero_without_a_process(host, monkeypatch, capsys):
    root, task_id, _, _ = host['task']()
    request = dict(owners=[100], roots=[str(root)], action='list')
    monkeypatch.setattr(runner.sys, 'stdin', io.StringIO(json.dumps(request)))
    assert runner._host_tasks_main() == 0
    output = capsys.readouterr()
    assert json.loads(output.out)['tasks'][0]['task_id'] == task_id
    assert output.err == ''
    monkeypatch.setattr(runner.sys, 'stdin', io.StringIO('{invalid'))
    assert runner._host_tasks_main() == 1
    output = capsys.readouterr()
    assert output.out == '' and '无法核实' in output.err


@pytest.mark.parametrize('fail', [False, True], ids=['utf8-response', 'utf8-full-error'])
def test_host_cli_uses_utf8_bytes_despite_gbk_stdio_wrappers(host, monkeypatch, fail):
    path = 'F:\\项目中文\\带"引号"\\目录'
    request = dict(owners=[100], roots=[path], action='list')
    expected = dict(tasks=[dict(root=path, task_id='python-' + 'a' * 32,
                               title='正在生成内部粒子', status='running')])
    error = '完整中文异常：' + path + '\\状态.json'
    received = []

    def dispatch(actual):
        received.append(actual)
        if fail:
            raise ValueError(error)
        return expected

    incoming = io.BytesIO(json.dumps(request, ensure_ascii=False).encode('utf-8'))
    outgoing, diagnostic = io.BytesIO(), io.BytesIO()
    # This reproduces isolated Python on Chinese Windows without starting a
    # process: text wrappers disagree with the explicit desktop UTF-8 wire.
    monkeypatch.setattr(runner.sys, 'stdin', io.TextIOWrapper(incoming, encoding='gbk'))
    monkeypatch.setattr(runner.sys, 'stdout', io.TextIOWrapper(outgoing, encoding='gbk'))
    monkeypatch.setattr(runner.sys, 'stderr', io.TextIOWrapper(diagnostic, encoding='gbk'))
    monkeypatch.setattr(runner, '_host_tasks', dispatch)
    assert runner._host_tasks_main() == (1 if fail else 0)
    assert received == [request]
    if fail:
        assert outgoing.getvalue() == b''
        assert diagnostic.getvalue().decode('utf-8') == '无法核实本软件的后台 Python 任务：' + error + '\n'
    else:
        assert json.loads(outgoing.getvalue().decode('utf-8')) == expected
        assert '正在生成内部粒子'.encode('utf-8') in outgoing.getvalue()
        assert diagnostic.getvalue() == b''


@pytest.mark.parametrize('action', ['list', '无效操作'], ids=['valid-json', 'full-utf8-error'])
def test_actual_isolated_runtime_cli_has_explicit_utf8_protocol(tmp_path, action):
    runtime = Path(__file__).resolve().parents[3] / '.local/runtime/python/python.exe'
    if not runtime.is_file():
        pytest.skip('Bundled product Python has not been prepared')
    # No owner IDs: this process only checks the wire, never inspects a task or
    # creates geometry. Its credentials-free environment matches the helper.
    request = dict(owners=[], roots=['F:\\项目中文\\带"引号"\\目录', str(tmp_path / '中文路径')],
                   action=action)
    flags = dict(creationflags=subprocess.CREATE_NO_WINDOW) if os.name == 'nt' else {}
    process = subprocess.run(
        [str(runtime), '-I', '-X', 'utf8=0', str(Path(runner.__file__).resolve()), '--host-tasks'],
        input=json.dumps(request, ensure_ascii=False).encode('utf-8'),
        capture_output=True, env=runner._environment(tmp_path, runtime), timeout=10, **flags)
    if action == 'list':
        assert process.returncode == 0, process.stderr.decode('utf-8')
        assert json.loads(process.stdout.decode('utf-8')) == {'tasks': []}
        assert process.stderr == b''
    else:
        assert process.returncode == 1
        assert process.stdout == b''
        assert process.stderr.decode('utf-8') == (
            '无法核实本软件的后台 Python 任务：后台任务操作必须为 list 或 cancel。\n')


@pytest.mark.parametrize('owners,roots', [([True], []), ([-1], []), (['100'], []),
                                        ([100], ['']), ([100], None)])
def test_invalid_host_scope_is_not_accepted(host, owners, roots):
    with pytest.raises(ValueError):
        runner.list_owned_tasks(owners, roots)


def test_process_snapshot_failure_is_not_reported_as_no_running_tasks(host, monkeypatch):
    host['task']()
    monkeypatch.setattr(runner, '_process_parents', lambda: (_ for _ in ()).throw(OSError('fixture snapshot failure')))
    with pytest.raises(OSError, match='snapshot failure'):
        runner.list_owned_tasks([100], [str(host['project'])])
