"""Authenticated historical-result navigation, with no solver or shared GUI."""
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import time

import pytest

from tianix_solver_mcp import engineering, engineering_actions, integration_tools, native_geometry, native_results, result_sources


ROOT = Path(__file__).resolve().parents[3]
JOB = 'job-readonly-history'
REVISION = 'b' * 64


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding='utf-8')


@pytest.fixture
def historical(tmp_path, monkeypatch):
    """Issue the ledger through the real public-reader admission path."""
    solver = dict(id='mpm.partitioned.solid-water', version='2.0.0', build='original-build')
    profile = dict(id='mpm.explicit', version='2.0.0', schema_sha256='a' * 64)
    frozen = dict(solver=solver, profile=profile)
    digest = hashlib.sha256(json.dumps(frozen).encode()).hexdigest()
    job = dict(job_id=JOB, workspace_id='original-workspace', solver=solver, input_digest=digest, status='succeeded')
    manifest = dict(job_id=JOB, revision=REVISION, complete=True,
        datasets=[dict(id='solid', fields=[])],
        provenance=dict(solver=solver, profile=profile, input_digest=digest))
    detail = dict(protocol='tianix-solver-integration/1.0.0', public_job=job,
        title='真实历史结果', resolved_input=dict(artifact_id='frozen-input', sha256=digest))
    calls = []

    class Management:
        def __init__(self, *_): pass
        def job_detail(self, key):
            calls.append(('detail', key))
            return copy.deepcopy(detail)

    class Public:
        def __init__(self, _base, _token, workspace):
            assert workspace == 'original-workspace'
            self.workspace_id = workspace
        def job(self, key): return copy.deepcopy(job)
        def results(self, key, revision=None):
            calls.append(('results', key, revision))
            return copy.deepcopy(manifest)
        def artifact_json(self, reference): return copy.deepcopy(frozen)

    monkeypatch.setattr(result_sources, 'SolverApiClient', Management)
    monkeypatch.setattr(result_sources, 'SolverIntegrationClient', Public)
    reader, source = result_sources.open_reference(tmp_path, dict(job_id=JOB))
    ledger = result_sources._path(tmp_path, JOB)
    return SimpleNamespace(root=tmp_path, source=source, manifest=manifest, ledger=ledger,
                           manifest_path=Path(source['manifest_path']), calls=calls, reader=reader)


def readonly_node(root):
    return next(item for item in engineering.reconcile(root)['nodes'] if item.get('read_only') is True)


def test_authenticated_history_is_a_result_without_job_cad_or_mesh_ownership(historical):
    h = historical
    original = {p: p.read_bytes() for p in (h.ledger, h.manifest_path)}
    h.calls.clear()
    first = engineering.reconcile(h.root)
    result = readonly_node(h.root)
    assert result['kind'] == 'result' and result['status'] == 'succeeded'
    assert result['parent'] == 'engineering-root'
    assert result['geometry_association'] == 'unbound'
    assert result['manifest_revision'] == REVISION
    assert result['source']['solver']['version'] == '2.0.0'
    assert result['source']['workspace_id'] == 'original-workspace'
    assert result['source']['manifest_path'] == str(h.manifest_path)
    assert result['action'] == dict(type='show_result', job_id=JOB, manifest_revision=REVISION,
        manifest_path=str(h.manifest_path), read_only=True)
    assert not any(item['kind'] == 'job' for item in first['nodes'])
    assert not (h.root / '.solver-integration/state.json').exists()
    assert not result.get('source_geometry') and not result.get('geometry_snapshots')
    assert engineering.reconcile(h.root) == first
    assert not h.calls, 'Native projection must not call HTTP or read numeric frames'
    assert all(p.read_bytes() == raw for p, raw in original.items())


@pytest.mark.parametrize('alteration', [
    'schema', 'read_only', 'status', 'workspace', 'bound', 'source_job', 'manifest_job',
    'revision', 'digest', 'solver', 'profile', 'incomplete', 'datasets', 'wrong_manifest_path',
    'missing_manifest', 'wrong_ledger_name', 'foreign_manifest', 'foreign_ledger',
    'missing_build', 'invalid_input_digest', 'invalid_schema_digest', 'invalid_revision',
])
def test_incoherent_or_uncontained_history_never_becomes_a_result(historical, alteration):
    h = historical
    source, manifest = copy.deepcopy(h.source), copy.deepcopy(h.manifest)
    if alteration == 'schema': source['schema'] = 'handwritten-show-result'
    elif alteration == 'read_only': source['read_only'] = False
    elif alteration == 'status': source['job_status'] = 'running'
    elif alteration == 'workspace': source['workspace_id'] = ''
    elif alteration == 'bound': source['geometry_association'] = 'current-cad'
    elif alteration == 'source_job': source['job_id'] = 'another-job'
    elif alteration == 'manifest_job': manifest['job_id'] = 'another-job'
    elif alteration == 'revision': manifest['revision'] = 'c' * 64
    elif alteration == 'digest': manifest['provenance']['input_digest'] = 'c' * 64
    elif alteration == 'solver': manifest['provenance']['solver']['version'] = '2.1.0'
    elif alteration == 'profile': manifest['provenance']['profile']['schema_sha256'] = 'c' * 64
    elif alteration == 'incomplete': manifest['complete'] = False
    elif alteration == 'datasets': manifest['datasets'] = []
    elif alteration in ('wrong_manifest_path', 'foreign_manifest'):
        source['manifest_path'] = str(h.root.parent / 'foreign.manifest.json')
    elif alteration == 'missing_build':
        source['solver']['build'] = manifest['provenance']['solver']['build'] = ''
    elif alteration == 'invalid_input_digest':
        source['input_digest'] = manifest['provenance']['input_digest'] = 'x' * 64
    elif alteration == 'invalid_schema_digest':
        source['profile']['schema_sha256'] = manifest['provenance']['profile']['schema_sha256'] = 'bad'
    elif alteration == 'invalid_revision':
        source['manifest_revision'] = manifest['revision'] = 'x' * 64
    write(h.ledger, source)
    write(h.manifest_path, manifest)
    if alteration == 'missing_manifest': h.manifest_path.unlink()
    elif alteration == 'wrong_ledger_name': h.ledger.rename(h.ledger.with_name('arbitrary.json'))
    elif alteration in ('foreign_manifest', 'foreign_ledger'):
        target = h.manifest_path if alteration == 'foreign_manifest' else h.ledger
        external = h.root.parent / (h.root.name + '-outside-' + target.name)
        target.replace(external)
        try: target.symlink_to(external)
        except OSError: pytest.skip('File symlink not available')
    projection = engineering.reconcile(h.root)
    assert not any(item.get('read_only') or (item.get('action') or {}).get('type') == 'show_result'
                   for item in projection['nodes'])


@pytest.mark.parametrize('filename', ['ledger', 'manifest_path'])
def test_resolved_file_containment_is_required_even_with_a_contained_lexical_path(historical, monkeypatch, filename):
    h = historical
    target = getattr(h, filename)
    real_resolve = Path.resolve
    expected = real_resolve(target)
    external = h.root.parent / 'other-project' / target.name
    def resolve(path, *args, **kwargs):
        result = real_resolve(path, *args, **kwargs)
        return external if result == expected else result
    # Exercise the same resolved-path check when Windows file symlink creation
    # is unavailable. The separate real-link cases remain explicit skips.
    monkeypatch.setattr(Path, 'resolve', resolve)
    assert engineering._readonly_result_sources(h.root) == []


def test_unrelated_or_stale_catalog_cannot_supply_readonly_tree_authority(historical):
    h = historical
    for revision, folder in [('c' * 64, 'foreign-revision'), (REVISION, 'same-revision')]:
        write(h.root / '.particraft/results/job' / revision / folder / 'catalog.json',
            dict(schema='particraft-native-result-cache/v1', job_id=JOB, manifest_revision=revision,
                 manifest_path='outside-project.json', result_source=dict(read_only=True)))
    result = readonly_node(h.root)
    assert 'catalog_path' not in result['action'], 'Unloaded read-only navigation uses the authenticated ResultReader'
    h.ledger.unlink()
    assert not any((item.get('action') or {}).get('type') == 'show_result'
                   for item in engineering.reconcile(h.root)['nodes'])


@pytest.mark.parametrize('owned_revision', [REVISION, 'c' * 64])
def test_same_job_owned_projection_only_coalesces_the_exact_result_revision(historical, owned_revision):
    h = historical
    state = dict(workspace_id='current-workspace', jobs={JOB:dict(status='succeeded')})
    integration_tools._save(h.root, state)
    write(h.root / 'results' / JOB / 'result-manifest.json', dict(job_id=JOB,
        revision=owned_revision, datasets=[dict(id='solid')]))
    original = (h.root / '.solver-integration/state.json').read_bytes()
    projection = engineering.reconcile(h.root)
    nodes = [item for item in projection['nodes'] if item['kind'] == 'result']
    assert len(nodes) == (1 if owned_revision == REVISION else 2)
    assert len([item for item in projection['nodes'] if item['kind'] == 'job']) == 1
    assert (h.root / '.solver-integration/state.json').read_bytes() == original


@pytest.fixture
def navigation(historical, monkeypatch):
    h = historical
    base = native_geometry.provider_paths(h.root, 'native')
    request_id = 'a' * 32
    result = readonly_node(h.root)
    request = dict(schema='particraft-engineering-request/v1', request_id=request_id,
        node_id=result['id'], action=result['action'], directory=str(h.root), runtime_id='current-runtime', pid=123)
    native_geometry.atomic_json(base / 'engineering-requests' / (request_id + '.json'), request)
    monkeypatch.setattr(engineering_actions, '_context', lambda *_: {})
    monkeypatch.setattr(integration_tools, '_client', lambda *_: pytest.fail('Must not create/borrow an owned workspace'))
    prepared = []
    def prepare(root, args, client, job_id):
        assert isinstance(client, result_sources.ResultReader)
        assert client.source['manifest_revision'] == REVISION
        assert not hasattr(client, 'submit') and not hasattr(client, 'cancel')
        prepared.append((args, client.source, job_id))
        native_geometry.atomic_json(base / 'command-results' / (request_id + '.json'), dict(ok=True, request_id=request_id))
        return root / 'verified-native-catalog.json', dict(manifest_revision=REVISION), {}
    monkeypatch.setattr(native_results, 'prepare', prepare)
    return h, base, request, prepared


def test_uncached_tree_click_uses_public_reader_without_creating_owned_jobs(navigation):
    h, base, request, prepared = navigation
    h.calls.clear()
    response = engineering_actions.invoke(h.root, dict(request_id=request['request_id']))
    assert response['ok'] and response['finished'] and len(prepared) == 1
    assert ('results', JOB, REVISION) in h.calls
    assert not (h.root / '.solver-integration/state.json').exists()
    assert (base / 'commands' / (request['request_id'] + '.json')).is_file()


def test_readonly_node_uses_reader_even_if_the_job_id_is_also_in_owned_state(navigation):
    h, _, request, prepared = navigation
    integration_tools._save(h.root, dict(workspace_id='new-workspace', jobs={JOB:dict(status='succeeded')}))
    original = (h.root / '.solver-integration/state.json').read_bytes()
    response = engineering_actions.invoke(h.root, dict(request_id=request['request_id']))
    assert response['ok'] and len(prepared) == 1
    assert prepared[0][1]['workspace_id'] == 'original-workspace'
    assert (h.root / '.solver-integration/state.json').read_bytes() == original


@pytest.mark.parametrize('alteration', ['action_revision', 'action_manifest', 'action_job', 'missing_ledger'])
def test_handwritten_or_changed_readonly_action_is_not_authority(navigation, alteration):
    h, base, request, prepared = navigation
    if alteration == 'action_revision': request['action']['manifest_revision'] = 'c' * 64
    elif alteration == 'action_manifest': request['action']['manifest_path'] = str(h.root / 'invented.json')
    elif alteration == 'action_job': request['action']['job_id'] = 'another-job'
    else: h.ledger.unlink()
    native_geometry.atomic_json(base / 'engineering-requests' / (request['request_id'] + '.json'), request)
    response = engineering_actions.invoke(h.root, dict(request_id=request['request_id']))
    assert not response['ok'] and response['finished']
    assert not prepared and not (base / 'commands' / (request['request_id'] + '.json')).exists()
