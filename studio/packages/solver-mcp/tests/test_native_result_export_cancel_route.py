"""Cancellation ownership and receipts; no desktop, encoder or solver runs."""
import copy
from pathlib import Path
from types import SimpleNamespace

import pytest

from tianix_solver_mcp import native_results, studio_mcp


@pytest.fixture
def native_cancel(tmp_path, monkeypatch):
    state = SimpleNamespace(
        root=tmp_path.resolve(),
        base=tmp_path / '.particraft/geometry/providers/native-test',
        target_id='export-owned-17', cancel_id='fedcba9876543210',
        current=dict(job_id='job-current', manifest_revision='a' * 64,
                     runtime_id='runtime-current', pid=12345),
        commands=[], reads=[], active_reads=[], sleeps=[], clock=0., created_at=1729234567.,
    )
    state.target_path = state.base / 'command-results' / (state.target_id + '.json')
    state.cancel_path = state.base / 'command-results' / (state.cancel_id + '.json')
    state.target = dict(action='export_results', request_id=state.target_id,
                        directory=str(state.root), runtime_id='runtime-current', pid=12345,
                        job_id='job-original', manifest_revision='b' * 64,
                        finished=False, status='pending', ok=True)
    state.target_responses = []
    state.ack = dict(action='cancel_result_export', request_id=state.cancel_id,
                     export_request_id=state.target_id, finished=True, ok=True,
                     status='cancel_requested', cancelled=False, cancel_requested=True)
    state.ack_responses = []

    def current(root):
        state.active_reads.append(Path(root))
        return copy.deepcopy(state.current)

    def write_command(path, value):
        state.commands.append((Path(path), copy.deepcopy(value)))

    def receipt(path):
        path = Path(path)
        state.reads.append(path)
        if path == state.target_path:
            return copy.deepcopy(state.target_responses.pop(0)
                                 if state.target_responses else state.target)
        if path == state.cancel_path:
            return copy.deepcopy(state.ack_responses.pop(0)
                                 if state.ack_responses else state.ack)
        pytest.fail(f'Unexpected receipt read: {path}')

    def sleep(duration):
        state.sleeps.append(duration)
        state.clock += 4.

    monkeypatch.setattr(native_results, 'active', current)
    monkeypatch.setattr(native_results.native_geometry, 'provider_paths', lambda root, provider: state.base)
    monkeypatch.setattr(native_results.native_geometry, 'atomic_json', write_command)
    monkeypatch.setattr(native_results.native_geometry, 'read_json', receipt)
    monkeypatch.setattr(native_results, 'uuid4', lambda: SimpleNamespace(hex=state.cancel_id))
    monkeypatch.setattr(native_results, 'time', SimpleNamespace(
        monotonic=lambda: state.clock, sleep=sleep, time=lambda: state.created_at))
    return state


@pytest.mark.parametrize('status', ['exported', 'failed', 'cancelled'])
def test_terminal_export_returns_its_original_status_without_cancelling_anything(native_cancel, status):
    state = native_cancel
    state.target.update(finished=True, status=status, ok=status == 'exported')
    state.current = None
    reports = state.root / 'reports'
    reports.mkdir()
    existing = reports / 'user-video.mp4'
    existing.write_bytes(b'previous completed user export')

    result = native_results.cancel_export(state.root, {'request_id': state.target_id})

    assert result['ok'] is True and result['status'] == 'already_finished'
    assert result['export_status'] == status
    assert result['cancelled'] is (status == 'cancelled')
    assert result['cancel_requested'] is False
    assert result['request_id'] == state.target_id
    assert result['status_path'] == str(state.target_path)
    assert 'cancel_request_id' not in result and 'cancel_status_path' not in result
    assert state.reads == [state.target_path]
    assert not state.commands and not state.active_reads and not state.sleeps
    assert existing.read_bytes() == b'previous completed user export'


@pytest.mark.parametrize('change', [
    None,
    {'action': 'show_results'},
    {'request_id': 'another-export'},
    {'directory': 'another-conversation'},
    {'action': None, 'finished': True, 'status': 'cancelled'},
])
def test_unknown_or_unowned_request_never_dispatches_a_cancellation(native_cancel, change):
    state = native_cancel
    if change is None:
        state.target = {}
    else:
        state.target.update(change)

    result = native_results.cancel_export(state.root, {'request_id': state.target_id})

    assert result['ok'] is False and result['status'] == 'unknown_request'
    assert result['cancelled'] is False and result['cancel_requested'] is False
    assert result['request_id'] == state.target_id
    assert result['status_path'] == str(state.target_path)
    assert 'cancel_request_id' not in result
    assert state.reads == [state.target_path]
    assert not state.commands and not state.active_reads and not state.sleeps


@pytest.mark.parametrize('current_change', [
    None, {'runtime_id': 'a-new-native-runtime'}, {'pid': 98765},
])
def test_pending_export_cannot_cancel_a_different_or_absent_native_runtime(native_cancel, current_change):
    state = native_cancel
    if current_change is None:
        state.current = None
    else:
        state.current.update(current_change)

    result = native_results.cancel_export(state.root, {'request_id': state.target_id})

    assert result['ok'] is False and result['status'] == 'unavailable'
    assert result['cancelled'] is False and result['cancel_requested'] is False
    assert result['request_id'] == state.target_id
    assert state.reads == [state.target_path] and state.active_reads == [state.root]
    assert not state.commands and not state.sleeps


def test_owned_pending_export_queues_one_scoped_command_and_returns_only_acknowledged_request(native_cancel):
    state = native_cancel
    result = native_results.cancel_export(state.root, dict(
        request_id=state.target_id, runtime_id='injected-runtime', pid=999,
        job_id='injected-job', manifest_revision='c' * 64, export_request_id='unrelated-export'))

    assert state.commands == [(state.base / 'commands' / (state.cancel_id + '.json'), dict(
        action='cancel_result_export', request_id=state.cancel_id,
        export_request_id=state.target_id, directory=str(state.root),
        runtime_id='runtime-current', pid=12345, job_id='job-current',
        manifest_revision='a' * 64, created_at=state.created_at))]
    assert result['ok'] is True and result['status'] == 'cancel_requested'
    assert result['cancelled'] is False and result['cancel_requested'] is True
    assert result['request_id'] == state.target_id
    assert result['cancel_request_id'] == state.cancel_id
    assert result['status_path'] == str(state.target_path)
    assert result['cancel_status_path'] == str(state.cancel_path)
    assert state.reads == [state.target_path, state.cancel_path, state.target_path]
    assert not state.sleeps


@pytest.mark.parametrize('terminal_status,expected_status', [
    ('cancelled', 'cancelled'), ('exported', 'already_finished'), ('failed', 'already_finished'),
])
def test_cancel_ack_is_reconciled_with_the_actual_terminal_export_receipt(native_cancel, terminal_status, expected_status):
    state = native_cancel
    state.target_responses = [copy.deepcopy(state.target), dict(
        state.target, finished=True, status=terminal_status)]

    result = native_results.cancel_export(state.root, {'request_id': state.target_id})

    assert result['ok'] is True and result['status'] == expected_status
    assert result['export_status'] == terminal_status
    assert result['cancelled'] is (terminal_status == 'cancelled')
    assert result['cancel_requested'] is True
    assert len(state.commands) == 1
    assert state.reads == [state.target_path, state.cancel_path, state.target_path]


@pytest.mark.parametrize('ack', [
    dict(ok=True, status='already_finished', export_status='exported',
         cancelled=False, cancel_requested=False),
    dict(ok=False, status='unknown_request', cancelled=False, cancel_requested=False,
         error='The target export is not active in this native runtime.'),
    dict(ok=False, status='cancel_requested', cancelled=False, cancel_requested=False,
         error='Native cancellation was rejected.'),
])
def test_native_ack_failure_or_existing_terminal_status_is_not_upgraded_or_relabelled(native_cancel, ack):
    state = native_cancel
    state.ack = dict(ack, finished=True, request_id='untrusted-cancel-id',
                     export_request_id='untrusted-target-id', status_path='wrong-target',
                     cancel_request_id='wrong-cancel-id', cancel_status_path='wrong-cancel-path')
    state.target_responses = [copy.deepcopy(state.target), dict(
        state.target, finished=True, status='cancelled')]

    result = native_results.cancel_export(state.root, {'request_id': state.target_id})

    assert {key: result[key] for key in ack} == ack
    assert result['request_id'] == state.target_id
    assert result['status_path'] == str(state.target_path)
    assert result['cancel_request_id'] == state.cancel_id
    assert result['cancel_status_path'] == str(state.cancel_path)
    assert state.reads == [state.target_path, state.cancel_path]
    assert len(state.commands) == 1 and not state.sleeps


def test_queued_cancel_timeout_does_not_claim_the_export_was_cancelled(native_cancel):
    state = native_cancel
    state.ack = {}

    result = native_results.cancel_export(state.root, {'request_id': state.target_id})

    assert result['ok'] is True and result['status'] == 'pending'
    assert result['cancelled'] is False and result['cancel_requested'] is False
    assert result['request_id'] == state.target_id
    assert result['cancel_request_id'] == state.cancel_id
    assert result['status_path'] == str(state.target_path)
    assert result['cancel_status_path'] == str(state.cancel_path)
    assert len(state.commands) == 1
    assert state.reads == [state.target_path, state.cancel_path]
    assert state.sleeps == [.05]


@pytest.mark.parametrize('args', [
    {}, *[{'request_id': value} for value in (
        None, True, False, 1, [], {}, '', 'x' * 129, '../outside', r'..\outside',
        '/absolute', r'C:\outside', 'export.json', 'has space', '含中文', 'id\n',
    )],
])
def test_invalid_request_identifier_is_rejected_before_any_native_read_or_write(native_cancel, args):
    state = native_cancel
    with pytest.raises(ValueError, match='request_id'):
        native_results.cancel_export(state.root, args)
    assert not state.commands and not state.reads and not state.active_reads and not state.sleeps


def test_studio_cancel_adapter_calls_native_route_without_any_legacy_operation(native_cancel, monkeypatch):
    state = native_cancel
    monkeypatch.setattr(studio_mcp.shared, '_project_root', lambda: state.root)
    adapter = studio_mcp.StudioAdapter.__new__(studio_mcp.StudioAdapter)

    def reject_legacy(*_args, **_kwargs):
        pytest.fail('Cancelling a native export must not use legacy HTTP, handles or workflow commands')

    adapter._resolve_handle = reject_legacy
    adapter.get_results = reject_legacy
    adapter.workflow = reject_legacy
    adapter.client = SimpleNamespace(_request=reject_legacy)
    result = adapter.cancel_result_export({'request_id': state.target_id})

    assert result['status'] == 'cancel_requested' and result['request_id'] == state.target_id
    assert len(state.commands) == 1


def test_cancel_tool_is_discoverable_and_dispatches_the_original_request_identifier(native_cancel, monkeypatch):
    state = native_cancel
    matches = [contract for name, _, contract in studio_mcp.EXTRA_TOOLS if name == 'cancel_result_export']
    assert len(matches) == 1
    assert matches[0]['required'] == ['request_id']
    assert matches[0]['properties']['request_id']['type'] == 'string'
    assert 'cancel_result_export' in studio_mcp.SOLVER_INDEPENDENT_TOOL_NAMES
    monkeypatch.setattr(studio_mcp.shared, '_project_root', lambda: state.root)
    adapter = studio_mcp.StudioAdapter.__new__(studio_mcp.StudioAdapter)
    adapter.workflow = lambda: {'solver': {'adapter': 'mpm'}}
    args = {'request_id': state.target_id}
    seen = []

    def cancel(value):
        seen.append(value)
        return {'ok': True, 'status': 'cancel_requested', 'request_id': value['request_id']}

    adapter.cancel_result_export = cancel
    result = adapter.invoke('cancel_result_export', args)

    assert seen == [args] and seen[0] is args
    assert result == {'ok': True, 'status': 'cancel_requested', 'request_id': state.target_id}
