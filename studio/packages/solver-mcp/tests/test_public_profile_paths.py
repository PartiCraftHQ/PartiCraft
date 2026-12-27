"""Offline discovery tests against byte-exact published 2.1.0 schema fixtures.

Fixture provenance and hashes are recorded alongside this artifact. No service,
App, numerical core or model conversation is used by this test module.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

from tianix_solver_mcp import integration_tools as tools

FIXTURES = Path(__file__).with_name('fixtures')
PUBLIC = {
    'schema': 'mpm-explicit-2.1.0.schema.json',
    'native_schema': 'native-parameters.schema.json',
    'catalog': 'parameter-catalog.json',
}
ERROR = '该点分路径未定位到规则'


class DiscoveryClient:
    def __init__(self, kind):
        self.raw = (FIXTURES/PUBLIC[kind]).read_bytes()
        self.value = json.loads(self.raw)
        self.requests = []
        digest = hashlib.sha256(self.raw).hexdigest()
        ref = dict(artifact_id='published-'+digest, sha256=digest)
        self.descriptor = dict(solver=deepcopy(tools.PINNED_SOLVER), revision='a'*64,
            input_profiles=[dict(id='mpm.explicit', schema=ref, parameter_catalog=ref)],
            discovery=dict(native_parameter_schema=ref, native_parameter_catalog=ref))

    def protocol(self):
        return dict(version='1.0.0')

    def solvers(self):
        return dict(solvers=[self.descriptor])

    def artifact_content(self, artifact_id):
        self.requests.append(artifact_id)
        return self.raw


@pytest.fixture
def published(tmp_path, monkeypatch):
    def make(kind):
        client = DiscoveryClient(kind)
        monkeypatch.setattr(tools, '_client', lambda root: (client, {}))
        return tmp_path, client
    return make


def select(client, pointer):
    value = client.value
    if 'parameters' in value.get('properties', {}):
        value = value['properties']['parameters']
    for key in pointer.split('/'):
        value = value[int(key)] if isinstance(value, list) else value[key]
    return value


@pytest.mark.parametrize('kind', ['schema', 'native_schema'])
@pytest.mark.parametrize('path,pointer', [
    ('contact.bodies[]', 'properties/contact/properties/bodies/items'),
    ('contact.bodies[].name', 'properties/contact/properties/bodies/items/properties/name'),
    ('contact.bodies[].geometry.shape', 'properties/contact/properties/bodies/items/properties/geometry/properties/shape'),
    ('contact.bodies[].motion_curve', 'properties/contact/properties/bodies/items/properties/motion_curve'),
    ('contact.bodies[].motion_curve[]', 'properties/contact/properties/bodies/items/properties/motion_curve/items'),
    ('contact.bodies[].motion_curve[].time', 'properties/contact/properties/bodies/items/properties/motion_curve/items/properties/time'),
    ('contact.bodies[].motion_curve[].displacement', 'properties/contact/properties/bodies/items/properties/motion_curve/items/properties/displacement'),
    ('contact.bodies[].motion_curve[].velocity[]', 'properties/contact/properties/bodies/items/properties/motion_curve/items/properties/velocity/items'),
    ('contact.bodies.motion_curve[].time', 'properties/contact/properties/bodies/items/properties/motion_curve/items/properties/time'),
])
def test_published_explicit_array_paths_return_exact_upstream_fragment(published, kind, path, pointer):
    root, client = published(kind)
    before = deepcopy(client.value)
    result = tools.invoke(root, 'get_solver_profile', dict(kind=kind, parameter_path=path, full=True))
    assert result['ok'] and result['value'] == select(client, pointer)
    assert Path(result['path']).read_bytes() == client.raw
    assert result['sha256'] == hashlib.sha256(client.raw).hexdigest()
    assert client.value == before
    assert 'host_guidance' not in result and 'next_step' not in result


@pytest.mark.parametrize('kind', ['schema', 'native_schema'])
@pytest.mark.parametrize('path,pointer', [
    ('contact', 'properties/contact'),
    ('contact.bodies', 'properties/contact/properties/bodies'),
    ('contact.bodies.name', 'properties/contact/properties/bodies/items/properties/name'),
    ('contact.bodies.motion_curve.time', 'properties/contact/properties/bodies/items/properties/motion_curve/items/properties/time'),
])
def test_existing_bare_paths_preserve_array_schema_and_implicit_elements(published, kind, path, pointer):
    root, client = published(kind)
    result = tools.invoke(root, 'get_solver_profile', dict(kind=kind, parameter_path=path))
    assert result['value'] == select(client, pointer)


@pytest.mark.parametrize('kind', ['schema', 'native_schema'])
@pytest.mark.parametrize('path', [
    'contact.bodies[].missing', 'contact.bodies[].name[]', 'contact.bodies[][]',
    'contact.bodies[0]', 'contact.bodies[', 'contact[].bodies',
    'grid.axes.x.segments[].start',
])
def test_invalid_or_unresolved_combinator_paths_still_report_real_error(published, kind, path):
    root, _ = published(kind)
    with pytest.raises(ValueError, match=ERROR):
        tools.invoke(root, 'get_solver_profile', dict(kind=kind, parameter_path=path))


@pytest.mark.parametrize('kind', ['schema', 'native_schema'])
def test_standard_json_pointer_full_schema_and_explicit_oneof_branch_are_unchanged(published, kind):
    root, client = published(kind)
    base = '/properties/parameters' if kind == 'schema' else ''
    body_pointer = base+'/properties/contact/properties/bodies/items'
    result = tools.invoke(root, 'get_solver_profile', dict(kind=kind, pointer=body_pointer))
    assert result['value'] == select(client, 'properties/contact/properties/bodies/items')
    oneof_pointer = base+'/properties/grid/properties/axes/properties/x/oneOf/0'
    result = tools.invoke(root, 'get_solver_profile', dict(kind=kind, pointer=oneof_pointer))
    assert result['value'] == select(client, 'properties/grid/properties/axes/properties/x/oneOf/0')
    assert tools.invoke(root, 'get_solver_profile', dict(kind=kind, full=True))['value'] == client.value
    with pytest.raises(ValueError):
        tools.invoke(root, 'get_solver_profile', dict(kind=kind, pointer=base+'/properties/contact/properties/missing'))


def test_wrapper_json_pointer_does_not_invent_missing_parameters_level(published):
    root, _ = published('schema')
    with pytest.raises(ValueError):
        tools.invoke(root, 'get_solver_profile', dict(pointer='/properties/contact/properties/bodies/items'))


@pytest.mark.parametrize('kind', ['catalog', 'native_catalog'])
def test_existing_catalog_array_prefix_filter_is_unchanged(published, kind):
    root, client = published('catalog')
    prefix = 'contact.bodies[]'
    result = tools.invoke(root, 'get_solver_profile', dict(kind=kind, parameter_path=prefix, full=True))
    expected = [p for p in client.value['parameters'] if p['path'].startswith(prefix+'.')]
    assert len(expected) == 32
    assert result['value'] == expected


@pytest.mark.parametrize('kind', ['schema', 'native_schema', 'catalog', 'native_catalog'])
def test_fragment_citations_resolve_to_exact_published_content(published, kind):
    root, client = published('catalog' if 'catalog' in kind else kind)
    result = tools.invoke(root, 'get_solver_profile', dict(kind=kind, parameter_path='contact.bodies[].geometry'))
    source = result['source']
    assert source['solver'] == client.descriptor['solver']
    assert source['descriptor_revision'] == client.descriptor['revision']
    assert source['profile'] == client.descriptor['input_profiles'][0]
    assert source['artifact']['sha256'] == result['sha256']
    selected = [tools._pointer(client.value, p) for p in result['selection']['pointers']]
    assert (selected if 'catalog' in kind else selected[0]) == result['value']


@pytest.mark.parametrize('kind', ['schema', 'native_schema'])
def test_published_annotation_and_extensions_remain_upstream_owned(published, kind):
    root, client = published(kind)
    native = client.value['properties'].get('parameters', client.value)
    rules = dict(npp_cell='upstream numeric rule', vendor_extension={'nested': [1, 2]})
    native['$comment'] = json.dumps(rules)
    native['x-vendor-new-field'] = {'any': ['unrestricted', {'extra': True}]}
    client.raw = json.dumps(client.value).encode()
    digest = hashlib.sha256(client.raw).hexdigest()
    # Fixture references deliberately share one object, as in DiscoveryClient.
    client.descriptor['input_profiles'][0]['schema']['sha256'] = digest
    result = tools.invoke(root, 'get_solver_profile', dict(kind=kind, full=True))
    assert result['value'] == client.value
    annotation = tools._pointer(client.value, result['published_rules']['pointer'])
    assert json.loads(annotation) == result['published_rules']['value'] == rules
    assert Path(result['path']).read_bytes() == client.raw


def test_ordinary_schema_comment_is_not_invented_as_numeric_rules(published):
    root, client = published('native_schema')
    client.value['$comment'] = 'vendor prose, not JSON'
    client.raw = json.dumps(client.value).encode()
    client.descriptor['input_profiles'][0]['schema']['sha256'] = hashlib.sha256(client.raw).hexdigest()
    result = tools.invoke(root, 'get_solver_profile', dict(kind='native_schema', pointer='/$comment'))
    assert result['value'] == 'vendor prose, not JSON'
    assert 'published_rules' not in result
    assert result['selection']['pointers'] == ['/$comment']


def test_rule_digest_mismatch_never_returns_or_saves_an_unverified_rule(published):
    root, client = published('schema')
    client.raw += b' '
    with pytest.raises(ValueError, match='摘要不匹配'):
        tools.invoke(root, 'get_solver_profile', dict(full=True))
    assert not list(root.glob('.solver-integration/schema-*.json'))
