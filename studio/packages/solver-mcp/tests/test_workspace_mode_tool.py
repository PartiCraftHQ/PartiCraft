"""Agent and desktop share actual mode receipts, without a native GUI fixture."""
import pytest

from tianix_solver_mcp import native_geometry as geometry
from tianix_solver_mcp import studio_mcp


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    engine = dict(status='ready', runtime_id='real-owned-runtime', pid=12345, active_directory=str(tmp_path))
    state = dict(engine=engine, workspace=dict(mode='post', pending=False))
    monkeypatch.setattr(geometry, 'task_result', lambda root: state)
    monkeypatch.setattr(geometry, 'engine_process_alive', lambda current: current.get('pid') == 12345)
    return tmp_path, state


def test_agent_uses_same_workspace_command_and_actual_acknowledgement(workspace, monkeypatch):
    root, state = workspace
    base = geometry.provider_paths(root, 'native')
    write = geometry.atomic_json
    def acknowledged(path, value):
        write(path, value)
        if path.parent == base / 'commands':
            assert value['action'] == 'workspace_mode' and value['mode'] == 'pre'
            navigation = geometry.read_json(base / 'engineering-navigation.json')
            assert navigation['request_id'] == value['request_id'] and navigation['pid'] == 12345
            state['workspace'] = dict(mode='pre', pending=False)
            write(base / 'command-results' / path.name, dict(ok=True, request_id=value['request_id']))
    monkeypatch.setattr(geometry, 'atomic_json', acknowledged)
    actual = geometry.set_workspace_mode(root, 'pre')
    assert actual['ok'] and actual['workspace']['mode'] == 'pre'


def test_no_acknowledgement_is_only_pending_not_claimed_as_displayed(workspace, monkeypatch):
    root, _ = workspace
    tick = [0.]
    monkeypatch.setattr(geometry.time, 'monotonic', lambda: tick[0])
    monkeypatch.setattr(geometry.time, 'sleep', lambda delay: tick.__setitem__(0, tick[0]+delay))
    actual = geometry.set_workspace_mode(root, 'pre', wait_seconds=.2)
    assert actual['ok'] and actual['pending']
    assert 'workspace' not in actual


def test_another_conversation_or_runtime_cannot_acknowledge_old_mode(workspace, monkeypatch):
    root, state = workspace
    original = geometry.atomic_json
    def replaced(path, value):
        original(path, value)
        if path.parent.name == 'commands': state['engine'] = dict(state['engine'], pid=54321)
    monkeypatch.setattr(geometry, 'atomic_json', replaced)
    with pytest.raises(ValueError, match='已切换'):
        geometry.set_workspace_mode(root, 'pre')


def test_new_navigation_supersedes_agent_mode_request(workspace, monkeypatch):
    root, _ = workspace
    base = geometry.provider_paths(root, 'native')
    original = geometry.atomic_json
    def superseded(path, value):
        original(path, value)
        if path.parent.name == 'commands': original(base / 'engineering-navigation.json', dict(request_id='newer'))
    monkeypatch.setattr(geometry, 'atomic_json', superseded)
    actual = geometry.set_workspace_mode(root, 'pre')
    assert actual['status'] == 'superseded' and not actual.get('pending')


def test_workspace_mode_is_advertised_as_solver_independent():
    assert 'set_workspace_mode' in studio_mcp.SOLVER_INDEPENDENT_TOOL_NAMES
    contract = next(item[2] for item in studio_mcp.NATIVE_GEOMETRY_TOOLS if item[0] == 'set_workspace_mode')
    assert contract['properties']['mode']['enum'] == ['pre', 'post']
