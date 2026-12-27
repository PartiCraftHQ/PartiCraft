"""Request/scene acknowledgement boundaries; no fixture proves native pixels."""
from pathlib import Path

import pytest

from tianix_solver_mcp import native_geometry as geometry, native_results as results


@pytest.fixture
def display(tmp_path, monkeypatch):
    base = geometry.provider_paths(tmp_path, 'native')
    request = dict(request_id='first', directory=str(tmp_path), runtime_id='runtime', pid=42,
                   job_id='job', manifest_revision='revision', dataset_id='solid', sample_id='last')
    engine = dict(status='ready', runtime_id='runtime', pid=42, active_directory=str(tmp_path))
    geometry.atomic_json(base / 'engine.json', engine)
    geometry.atomic_json(base / 'display-requests/first.json', request)
    geometry.atomic_json(base / 'result-request.json', request)
    monkeypatch.setattr(geometry, 'engine_process_alive', lambda _value: True)
    clock = [0.]
    monkeypatch.setattr(results.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(results.time, 'sleep', lambda delay: clock.__setitem__(0, clock[0] + delay))
    return tmp_path, base, request, engine, clock


def acknowledge(base, request, **changes):
    ack = dict(request, ok=True, available=True, pending=False, enabled=True)
    ack.update(changes)
    geometry.atomic_json(base / 'command-results/first.json', ack)
    geometry.atomic_json(base / 'result-state.json', ack)


def test_timeout_then_late_matching_ack_is_queryable_without_reloading(display):
    root, base, request, _, clock = display
    first = results.display_status(root, 'first', .2)
    assert first['status'] == 'queued' and first['timed_out'] and not first['applied']
    assert .2 <= clock[0] < .3
    assert first['query'] == dict(request_id='first', max_wait_seconds=30)
    acknowledge(base, request)
    second = results.display_status(root, 'first')
    assert second['status'] == 'applied' and second['applied'] and not second['pending']
    assert not list((base / 'commands').glob('*'))
    assert Path(second['status_path']).is_file()


@pytest.mark.parametrize('key', ['request_id', 'directory', 'runtime_id', 'pid', 'job_id',
                               'manifest_revision', 'dataset_id', 'sample_id'])
def test_foreign_or_old_ack_never_applies_this_selection(display, key):
    root, base, request, _, _ = display
    acknowledge(base, request, **{key: 43 if key == 'pid' else 'another'})
    value = results.display_status(root, 'first')
    assert not value['applied'] and value['pending']
    assert all(value[k] == request[k] for k in request)


def test_newer_request_supersedes_old_ack_without_overwriting_new_request(display):
    root, base, request, _, _ = display
    newer = dict(request, request_id='new', job_id='other-job', manifest_revision='other-revision')
    geometry.atomic_json(base / 'result-request.json', newer)
    acknowledge(base, request)
    assert results.display_status(root, 'first')['status'] == 'superseded'
    assert geometry.read_json(base / 'result-request.json') == newer


@pytest.mark.parametrize('state,condition', [('pane_collapsed', 'expand_model_panel'),
    ('owner_minimized', 'restore_owner_window'), ('background_conversation', 'activate_conversation')])
def test_unavailable_surface_reports_restore_condition_without_forcing_host(display, state, condition):
    root, base, request, engine, _ = display
    acknowledge(base, request)
    host = dict(parent='desktop', request_id='host', visible=state != 'pane_collapsed')
    geometry.atomic_json(base / 'host.json', host)
    if state == 'owner_minimized':
        geometry.atomic_json(base / 'host-ack.json', dict(host, reason='owner_minimized'))
    if state == 'background_conversation':
        geometry.atomic_json(base / 'engine.json', dict(engine, active_directory=str(root / 'other-chat')))
    before = (base / 'host.json').read_bytes()
    value = results.display_status(root, 'first', 3)
    assert value['status'] == state and value['wait_condition'] == condition
    assert value['pending'] and not value['applied']
    assert (base / 'host.json').read_bytes() == before
    if state == 'pane_collapsed':
        geometry.atomic_json(base / 'host.json', dict(host, visible=True))
        geometry.atomic_json(base / 'host-ack.json', dict(host, visible=True, hosted=True,
            runtime_id=request['runtime_id'], active_directory=str(root)))
        assert results.display_status(root, 'first')['status'] == 'applied'


def test_matching_scene_requires_matching_host_ack(display):
    root, base, request, _, _ = display
    acknowledge(base, request)
    host = dict(parent='desktop', request_id='new-host', visible=True)
    geometry.atomic_json(base / 'host.json', host)
    geometry.atomic_json(base / 'host-ack.json', dict(host, request_id='old-host', hosted=True))
    value = results.display_status(root, 'first')
    assert value['status'] == 'awaiting_viewport' and value['wait_condition'] == 'matching_host_ack'


@pytest.mark.parametrize('selected,applied,names', [(0, 'x', ['x', 'y', 'z']),
    ('0', 'x', ['x', 'y', 'z']), ('zz', 2, ['xx', 'yy', 'zz']), (0, 'magnitude', ['value'])])
def test_component_index_name_aliases_do_not_leave_correct_scene_pending(display, selected, applied, names):
    root, base, request, _, _ = display
    catalog = root / 'catalog.json'
    geometry.atomic_json(catalog, dict(dataset=dict(fields=[dict(id='field', components=names)])))
    request.update(catalog_path=str(catalog), field_id='field', component=selected)
    geometry.atomic_json(base / 'display-requests/first.json', request)
    geometry.atomic_json(base / 'result-request.json', request)
    acknowledge(base, request, component=applied)
    assert results.display_status(root, 'first')['status'] == 'applied'


def test_minimized_owner_is_distinct_from_user_collapsed_panel(display):
    root, base, _, _, _ = display
    geometry.atomic_json(base / 'host.json', dict(parent='desktop', visible=False, visibility_reason='owner_minimized'))
    assert results.display_status(root, 'first')['status'] == 'owner_minimized'


def test_matching_ack_cannot_confirm_scene_replaced_since_ack(display):
    root, base, request, _, _ = display
    acknowledge(base, request)
    geometry.atomic_json(base / 'result-state.json', dict(request, job_id='other', pending=True))
    assert results.display_status(root, 'first')['status'] == 'loading'


def test_startup_failure_is_terminal_and_keeps_cached_source(display):
    root, base, request, engine, _ = display
    geometry.atomic_json(base / 'engine.json', dict(engine, status='error', error='Qt 窗口插件未能加载'))
    value = results.display_status(root, 'first')
    assert not value['ok'] and not value['pending'] and value['status'] == 'failed'
    assert value['error'] == 'Qt 窗口插件未能加载'
    assert geometry.read_json(base / 'display-requests/first.json') == request


def test_pending_common_setter_queries_existing_request_without_solver_or_new_load(display, monkeypatch):
    from tianix_solver_mcp import integration_tools
    root, base, request, _, _ = display
    geometry.atomic_json(base / 'result-state.json', dict(request, pending=True, available=False))
    monkeypatch.setattr(integration_tools, '_result_context', lambda *_args: pytest.fail('Must not switch compute job'))
    value = integration_tools.set_result_view(root, dict(field='pressure'), {})
    assert value['request_id'] == 'first' and value['pending']
    assert not list((base / 'commands').glob('*'))


@pytest.mark.parametrize('wait', [-1, 31, float('nan'), float('inf')])
def test_wait_is_bounded(display, wait):
    with pytest.raises(ValueError, match='0 至 30'):
        results.display_status(display[0], 'first', wait)
