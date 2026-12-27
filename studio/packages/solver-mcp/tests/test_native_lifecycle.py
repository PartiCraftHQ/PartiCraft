"""Shutdown protocol plus owned Python-fixture OS handle tests; never CAD."""
from copy import deepcopy
import hashlib
import math
from pathlib import Path
import subprocess
import sys

import pytest

from tianix_solver_mcp import native_lifecycle as life


@pytest.fixture
def owned(tmp_path, monkeypatch):
    root = tmp_path / 'owned-project'
    base = life.g.provider_paths(root, 'native')
    runtime = tmp_path / 'managed-native-runtime'
    state = dict(provider='native', pid=12345, runtime_id='owned-runtime', runtime_base=str(runtime),
                 process_identity={'executable': str(tmp_path / 'native.exe'), 'created_token': '111'},
                 active_directory=str(root))
    life.g.atomic_json(base / 'engine.json', state)
    life.g.atomic_json(runtime / 'engine.json', state)
    model = root / 'models/source.FCStd'
    model.parent.mkdir(parents=True)
    model.write_bytes(b'original source asset')
    waits = []
    class Process:
        closed = False
        terminated = False
        stopped = False
        save_ack = False
        def wait(self, seconds):
            waits.append(seconds)
            if self.save_ack:
                marker = life.g.read_json(base / 'shutdown.json')
                life.g.atomic_json(base / 'shutdown-ack.json', dict(marker, save_completed=True))
            return self.stopped or self.terminated
        def terminate(self):
            assert life.g.read_json(base / 'shutdown.json')['disposition'] == 'discard'
            self.terminated = True
        def close(self):
            self.closed = True
    process = Process()
    opened = []
    def open_process(actual, *, allow_terminate):
        opened.append((deepcopy(actual), allow_terminate))
        return process
    monkeypatch.setattr(life.g, 'engine_process_alive', lambda _: True)
    monkeypatch.setattr(life, '_open_process', open_process)
    return root, base, runtime, state, process, opened, waits, model


def request(state, **extra):
    return dict(expected_engine=state, save=False, force_after_timeout=True, grace_seconds=0, **extra)


def test_discard_marker_precedes_verified_force_and_original_asset_is_unchanged(owned):
    root, base, runtime, state, process, opened, waits, model = owned
    before = model.read_bytes()
    result = life.shutdown_engine(root, request(state))
    assert result['ok'] and result['stopped'] and result['forced']
    assert result['save_requested'] is False and result['save_completed'] is False
    assert opened == [(state, True)]
    assert process.closed and process.terminated
    assert waits == [0, 2]
    marker = life.g.read_json(base / 'shutdown.json')
    assert marker['pid'] == state['pid'] and marker['runtime_id'] == state['runtime_id']
    assert marker['directory'] == str(root)
    assert life.g.read_json(runtime / 'control.json')['request_id'] == marker['request_id']
    assert model.read_bytes() == before


def test_cooperative_exit_does_not_force(owned):
    root, _, _, state, process, _, _, _ = owned
    process.stopped = True
    result = life.shutdown_engine(root, request(state))
    assert result['stopped'] and not result['forced']
    assert not process.terminated


def test_save_requires_matching_native_ack_and_never_opens_terminate_access(owned):
    root, _, _, state, process, opened, _, _ = owned
    process.stopped = True
    process.save_ack = True
    result = life.shutdown_engine(root, dict(expected_engine=state, save=True))
    assert result['ok'] and result['stopped'] and result['save_completed']
    assert opened == [(state, False)]
    assert not process.terminated and process.closed


def test_save_missing_ack_does_not_claim_save_success(owned):
    root, _, _, state, process, _, _, _ = owned
    process.stopped = True
    result = life.shutdown_engine(root, dict(expected_engine=state, save=True))
    assert not result['ok'] and result['stopped'] and not result['save_completed']
    assert result['diagnostic'] == 'save_acknowledgement_missing'


def test_busy_save_stays_bounded_without_killing_the_unsaved_process(owned):
    root, _, _, state, process, _, waits, _ = owned
    result = life.shutdown_engine(root, dict(expected_engine=state, save=True, grace_seconds=0))
    assert not result['ok'] and not result['stopped'] and not result['forced']
    assert result['diagnostic'] == 'native_shutdown_not_confirmed'
    assert waits == [0]
    assert not process.terminated and process.closed


def test_recycled_pid_or_changed_creation_receipt_never_reaches_process_open(owned):
    root, base, _, state, _, opened, _, _ = owned
    life.g.atomic_json(base / 'engine.json', dict(state, process_identity={**state['process_identity'], 'created_token': '222'}))
    result = life.shutdown_engine(root, request(state))
    assert not result['ok'] and result['diagnostic'] == 'engine_receipt_changed'
    assert opened == [] and not (base / 'shutdown.json').exists()


def test_other_active_project_cannot_be_closed_through_old_context(owned):
    root, base, runtime, state, _, opened, _, _ = owned
    life.g.atomic_json(runtime / 'engine.json', dict(state, active_directory=str(root.parent / 'other-project')))
    result = life.shutdown_engine(root, request(state))
    assert not result['ok'] and result['diagnostic'] == 'runtime_owner_changed'
    assert opened == [] and not (base / 'shutdown.json').exists()


def test_valid_handle_without_managed_registry_proof_is_not_signalled(owned, monkeypatch):
    root, base, _, state, process, _, _, _ = owned
    monkeypatch.setattr(life.g, 'engine_process_alive', lambda _: False)
    result = life.shutdown_engine(root, request(state))
    assert result['diagnostic'] == 'managed_process_identity_unverified'
    assert not process.terminated and process.closed
    assert not (base / 'shutdown.json').exists()


def test_handle_identity_change_never_writes_discard_marker(owned, monkeypatch):
    root, base, _, state, _, _, _, _ = owned
    def deny(*args, **kwargs):
        raise life.ProcessProofError('process_identity_changed')
    monkeypatch.setattr(life, '_open_process', deny)
    result = life.shutdown_engine(root, request(state))
    assert result['diagnostic'] == 'process_identity_changed'
    assert not result['stopped'] and not (base / 'shutdown.json').exists()


def test_already_stopped_discard_does_not_replay_or_claim_saved(owned, monkeypatch):
    root, base, _, state, _, _, _, _ = owned
    def stopped(*args, **kwargs):
        raise life.ProcessProofError('stopped')
    monkeypatch.setattr(life, '_open_process', stopped)
    result = life.shutdown_engine(root, request(state))
    assert result['ok'] and result['stopped'] and not result['save_completed']
    assert not (base / 'shutdown.json').exists()


def test_completed_save_ack_is_reused_after_later_normal_exit(owned, monkeypatch):
    root, base, _, state, process, _, _, _ = owned
    first = life.shutdown_engine(root, dict(expected_engine=state, save=True, grace_seconds=0))
    assert first['stopped'] is False
    marker = life.g.read_json(base / 'shutdown.json')
    life.g.atomic_json(base / 'shutdown-ack.json', dict(marker, save_completed=True))
    def stopped(*args, **kwargs):
        raise life.ProcessProofError('stopped')
    monkeypatch.setattr(life, '_open_process', stopped)
    retry = life.shutdown_engine(root, dict(expected_engine=state, save=True))
    assert retry['ok'] and retry['stopped'] and retry['save_completed']
    assert life.g.read_json(base / 'shutdown.json')['request_id'] == marker['request_id']


def test_pending_same_disposition_reuses_request_id(owned):
    root, base, _, state, process, _, _, _ = owned
    args = dict(expected_engine=state, save=True, grace_seconds=0)
    first = life.shutdown_engine(root, args)
    second = life.shutdown_engine(root, args)
    assert first['request_id'] == second['request_id']


def test_project_scope_mismatch_is_refused_before_process_access(owned, monkeypatch):
    root, base, _, state, _, opened, _, _ = owned
    monkeypatch.setattr(life.g, '_engine_owns_project', lambda *_: False, raising=False)
    result = life.shutdown_engine(root, request(state))
    assert result['diagnostic'] == 'runtime_project_mismatch'
    assert opened == [] and not (base / 'shutdown.json').exists()


def test_malformed_physical_directory_returns_diagnostic_without_signalling(owned):
    root, base, runtime, state, _, opened, _, _ = owned
    life.g.atomic_json(runtime / 'engine.json', dict(state, active_directory={'bad': 'type'}))
    result = life.shutdown_engine(root, request(state))
    assert result['diagnostic'] == 'runtime_owner_changed'
    assert opened == [] and not (base / 'shutdown.json').exists()


@pytest.mark.parametrize('extra', [{'grace_seconds': math.nan}, {'grace_seconds': math.inf},
                                  {'grace_seconds': -1}, {'grace_seconds': 16},
                                  {'save': True, 'force_after_timeout': True},
                                  {'save': 'false'}, {'force_after_timeout': 1}])
def test_invalid_lifecycle_options_have_no_side_effects(owned, extra):
    root, base, _, state, _, opened, _, _ = owned
    with pytest.raises(ValueError):
        life.shutdown_engine(root, {**request(state), **extra})
    assert opened == [] and not (base / 'shutdown.json').exists()


def test_pid_only_request_is_not_a_shutdown_authority(owned):
    root, base, _, state, _, opened, _, _ = owned
    with pytest.raises(ValueError, match='创建身份'):
        life.shutdown_engine(root, request({'pid': state['pid']}))
    assert opened == [] and not (base / 'shutdown.json').exists()


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows HANDLE implementation')
def test_real_owned_python_fixture_is_stopped_via_its_verified_creation_handle():
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
    try:
        identity = life.g.process_identity(child.pid)
        assert identity and identity['created_token']
        handle = life._WindowsProcess({'pid': child.pid, 'process_identity': identity}, allow_terminate=True)
        try:
            assert not handle.wait(0)
            handle.terminate()
            assert handle.wait(2)
        finally:
            handle.close()
        child.wait(timeout=2)
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=2)


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows HANDLE implementation')
def test_real_owned_python_fixture_with_wrong_creation_token_remains_alive():
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
    try:
        identity = life.g.process_identity(child.pid)
        assert identity
        with pytest.raises(life.ProcessProofError, match='identity_changed'):
            life._WindowsProcess({'pid': child.pid, 'process_identity': {**identity, 'created_token': 'wrong'}},
                                 allow_terminate=True)
        assert child.poll() is None
    finally:
        child.kill()
        child.wait(timeout=2)


def test_busy_save_withdraws_its_quit_so_returning_to_app_cannot_exit_later(owned):
    root, base, runtime, state, process, _, _, _ = owned
    result = life.shutdown_engine(root, dict(expected_engine=state, save=True, grace_seconds=0))
    assert not result['ok'] and not result['stopped'] and not process.terminated
    assert life.g.read_json(runtime / 'control.json')['quit'] is False
    assert life.g.read_json(base / 'host.json')['quit'] is False
    assert life.g.read_json(base / 'shutdown.json')['disposition'] == 'withdrawn'
