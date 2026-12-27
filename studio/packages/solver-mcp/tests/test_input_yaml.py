"""Native-model YAML lexical compatibility and the retained wrapper readers."""
from copy import deepcopy
import importlib
import json

import pytest
import yaml


def test_plain_scientific_numbers_cover_sign_exponent_case_and_decimal_forms():
    from tianix_solver_mcp.input_yaml import load_native_yaml
    values = {
        '3e6': 3000000.0, '3.0e6': 3000000.0, '+3E6': 3000000.0,
        '-3e+6': -3000000.0, '3e-6': 0.000003,
        '.3e-2': 0.003, '-.3E2': -30.0, '3.e6': 3000000.0,
    }
    for literal, expected in values.items():
        parsed = load_native_yaml('value: ' + literal)
        assert isinstance(parsed['value'], float), literal
        assert parsed['value'] == expected, literal


def test_quoted_explicit_and_malformed_scientific_text_stays_text():
    from tianix_solver_mcp.input_yaml import load_native_yaml
    values = {'"3.0e6"': '3.0e6', "'3e6'": '3e6', '!!str 3e6': '3e6',
              '3e': '3e', '3e+': '3e+', '3e6x': '3e6x'}
    for literal, expected in values.items():
        assert load_native_yaml('value: ' + literal)['value'] == expected


def test_loader_is_local_safe_and_keeps_existing_scalar_anchor_semantics():
    from tianix_solver_mcp import input_yaml
    parent_resolvers = deepcopy(yaml.SafeLoader.yaml_implicit_resolvers)
    assert yaml.safe_load('value: 3e6')['value'] == '3e6'
    importlib.reload(input_yaml)
    assert yaml.SafeLoader.yaml_implicit_resolvers == parent_resolvers
    assert yaml.safe_load('value: 3.0e6')['value'] == '3.0e6'
    ordinary = '''
defaults: &defaults {flag: on, disabled: no, integer: 012, decimal: 1.25}
copy: {<<: *defaults, date: 2026-10-18, nothing: null}
alias: *defaults
'''
    loaded = input_yaml.load_native_yaml(ordinary)
    assert loaded == yaml.safe_load(ordinary)
    assert loaded['alias'] is loaded['defaults']
    with pytest.raises(yaml.constructor.ConstructorError):
        input_yaml.load_native_yaml('!!python/object/apply:builtins.list [[1, 2]]')
    assert yaml.SafeLoader.yaml_implicit_resolvers == parent_resolvers


def test_retained_model_spec_contract_phase_and_ledger_use_same_decoder(monkeypatch, tmp_path):
    from tianix_solver_mcp import input_yaml, server, studio_mcp, studio_model_tools
    parsed_by = []

    def decoder_for(owner):
        def decode(source):
            parsed = input_yaml.load_native_yaml(source)
            parsed_by.append((owner, parsed['material']['E']))
            return parsed
        return decode

    monkeypatch.setattr(server, 'load_native_yaml', decoder_for('server'))
    monkeypatch.setattr(studio_model_tools, 'load_native_yaml', decoder_for('studio'))
    state = dict(particle_set_id='owned-particle-set')
    monkeypatch.setattr(server, '_project_root', lambda: tmp_path)
    monkeypatch.setattr(server, '_load_state', lambda: state)
    monkeypatch.setattr(server, '_save_state', lambda **updates: state.update(updates))
    (tmp_path / 'reports').mkdir()
    uploads, specs = [], []

    class Client:
        def upload_bytes(self, content, filename):
            uploads.append((content, filename))
            return dict(file_id='owned-input')

        def validate_spec(self, spec):
            specs.append(spec)
            return dict(validation_id='owned-validation')

        def particle_set(self, identifier):
            assert identifier == 'owned-particle-set'
            return dict(spacing=0.001, count=8, units='m', boundary_conditions=[])

    source = '''
grid: {nx: 1, ny: 1, nz: 1, Lx: 0.001, Ly: 0.001, Lz: 0.001, origin: [0, 0, 0]}
particles: {enabled: true, npp_cell: 8, box: [0, 0, 0, 0.001, 0.001, 0.001]}
water: {enabled: false}
material: {model: linear_elastic, density: 1000, E: 3.0e6, nu: 0.3}
solver: {backend: cpu, dt: 1e-6, total_time: 1e-3, output_stride: 1e2}
output: {dir: results, write_npz: true}
loads: {body_acceleration: [0, 0, -9.81]}
'''
    adapter = studio_mcp.StudioAdapter.__new__(studio_mcp.StudioAdapter)
    adapter.client = Client()
    result = adapter.create_model(dict(input_yaml=source, assumptions=['Keep original values.']))
    assert parsed_by == [('server', 3000000.0), ('server', 3000000.0),
                         ('studio', 3000000.0), ('studio', 3000000.0)]
    assert uploads == [(source.encode('utf8'), 'model.yaml')]
    assert specs[0]['solver']['total_time'] == 0.001
    assert specs[0]['solver']['output_stride'] == 100
    assert specs[0]['particle_sets'] == dict(particles='owned-particle-set')
    assert result['parameter_ledger']['parameters']['material']['E'] == 3000000.0
    saved = json.loads((tmp_path / 'reports/parameters.json').read_text('utf8'))
    assert saved['parameters']['solver']['dt'] == 0.000001
    assert saved['assumptions'] == ['Keep original values.']
