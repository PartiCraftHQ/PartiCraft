"""Composition retries must address parts by their original input index."""
import json

import pytest

from tianix_solver_mcp import integration_tools as tools, precision_cad


def test_prepare_ids_survive_role_sort_filter_and_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, '_resolve_active_cad_document', lambda *a: ('doc', 1))
    calls = []

    def prepare(root, name, request, **kwargs):
        calls.append((request['role_tag'], request['operation_id']))
        return dict(ok=True, discretization_guide={})

    class Prepared(Exception):
        pass

    def stop_at_grid(guides):
        raise Prepared

    monkeypatch.setattr(precision_cad, 'invoke', prepare)
    monkeypatch.setattr(tools, '_union_grid_guides', stop_at_grid)
    args = dict(operation_id='compose', parts=[
        dict(name='lower', role='fluid'),
        dict(name='unused', role='rigid'),
        dict(name='wall', role='rigid', role_tag='surface'),
        dict(name='upper', role='fluid'),
    ], overrides=dict(rigids=[dict(mesh='asset:surface')]))
    for _ in range(2):
        with pytest.raises(Prepared):
            tools._compose_solver_case(tmp_path, args)
    receipt, = (tools._record(tmp_path).parent / 'compose').glob('*.json')
    parent = json.loads(receipt.read_bytes())['parent']
    expected = [(tag, tools._compose_child(parent, 'prepare', i)['operation_id'])
                for i, tag in [(2, 'surface'), (0, 'fluid_lower_particles'), (3, 'fluid_upper_particles')]]
    assert calls == expected * 2
    with pytest.raises(ValueError, match='operation_conflict'):
        tools._compose_solver_case(tmp_path, dict(args, parts=args['parts'][::-1]))
    assert calls == expected * 2
