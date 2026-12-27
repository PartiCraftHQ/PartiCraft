from types import SimpleNamespace
import pytest
from tianix_solver_mcp.studio_mcp import StudioAdapter
from tianix_solver_mcp.server import SolverMcpAdapter
from tianix_solver_mcp import studio_mcp
from test_integration_tools import setup
import json
from pathlib import Path


def test_standalone_mcp_can_discover_materials_without_studio():
    obj = SolverMcpAdapter.__new__(SolverMcpAdapter)
    obj.client = SimpleNamespace(capabilities=lambda: {'material_models': [{'id': 'mohr_coulomb'}]})
    assert obj.get_solver_capabilities({})['capabilities']['material_models'][0]['id'] == 'mohr_coulomb'


def test_material_lookup_uses_public_client_even_while_a_decision_is_pending(setup, monkeypatch):
    root, client = setup
    obj = StudioAdapter.__new__(StudioAdapter)
    obj.workflow = lambda: dict(solver=dict(adapter='mpm'), pending={'stage': 'physics'})
    obj.client = SimpleNamespace(material_schema=lambda _: pytest.fail('Retired material route'))
    monkeypatch.setattr(studio_mcp.shared, '_project_root', lambda: root)
    result = obj.invoke('get_material_schema', {'full': True})
    assert result['ok'] and result['value'] == json.loads(client.raw_rule)
    assert Path(result['path']).read_bytes() == client.raw_rule
    assert not client.requests, 'Reading the catalog must not validate or submit a model'


def test_external_fem_does_not_receive_mpm_material_capabilities():
    obj = StudioAdapter.__new__(StudioAdapter)
    obj.workflow = lambda: dict(solver=dict(adapter='abaqus', id='abq'))
    obj.compute_client = lambda: SimpleNamespace(state=lambda: {})
    obj.client = SimpleNamespace(material_schema=lambda _: pytest.fail('MPM materials cannot serve Abaqus'))
    with pytest.raises(ValueError, match='当前选择的是Abaqus.*create_abaqus_input'):
        obj.invoke('get_material_schema', {'model': 'mohr_coulomb'})
