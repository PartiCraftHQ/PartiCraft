import copy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tianix_solver_mcp import integration_tools, result_sources


@pytest.fixture
def service(monkeypatch):
    solver = dict(id='mpm.partitioned.solid-water', version='2.0.0', build='frozen-old-build')
    profile = dict(id='mpm.explicit', version='2.0.0', schema_sha256='a' * 64)
    frozen = dict(solver=solver, profile=profile)
    digest = hashlib.sha256(json.dumps(frozen).encode()).hexdigest()
    job = dict(job_id='job-old', workspace_id='workspace-original', solver=solver,
               input_digest=digest, status='succeeded')
    manifest = dict(job_id='job-old', revision='b' * 64, datasets=[], complete=True,
                    provenance=dict(solver=solver, profile=profile, input_digest=digest))
    detail = dict(protocol='tianix-solver-integration/1.0.0', public_job=job,
                  workspace_id='workspace-original', title='真实历史结果',
                  resolved_input=dict(artifact_id='frozen-input', sha256=digest))
    calls = []

    class Management:
        def __init__(self, *_):
            pass

        def job_detail(self, key):
            calls.append(('detail', key))
            return copy.deepcopy(detail)

    class Public:
        def __init__(self, base, token, workspace):
            assert workspace == 'workspace-original'
            self.workspace_id = workspace

        def job(self, key):
            calls.append(('job', key))
            return copy.deepcopy(job)

        def results(self, key, revision=None):
            calls.append(('results', key, revision))
            return copy.deepcopy(manifest)

        def artifact_json(self, ref):
            assert ref == detail['resolved_input']
            calls.append(('frozen-input',))
            return copy.deepcopy(frozen)

    monkeypatch.setattr(result_sources, 'SolverApiClient', Management)
    monkeypatch.setattr(result_sources, 'SolverIntegrationClient', Public)
    return dict(job=job, manifest=manifest, detail=detail, frozen=frozen, calls=calls)


def test_frozen_foreign_result_is_separate_from_jobs_and_has_no_mutation_methods(tmp_path, service):
    before = {'workspace_id': 'current-workspace', 'validations': {'keep': {}}, 'jobs': {}}
    integration_tools._save(tmp_path, before)
    state_path = tmp_path / '.solver-integration/state.json'
    raw = state_path.read_bytes()
    reader, source = result_sources.open_reference(tmp_path, {'job_id': 'job-old'})
    assert source['solver']['version'] == '2.0.0'
    assert source['workspace_id'] == 'workspace-original'
    assert source['read_only'] is True and source['geometry_association'] == 'unbound'
    assert state_path.read_bytes() == raw
    assert not hasattr(reader, 'submit') and not hasattr(reader, 'command') and not hasattr(reader, 'validate')
    assert reader.results('job-old')['revision'] == 'b' * 64
    assert reader.results('job-old', revision='b' * 64)['revision'] == 'b' * 64
    with pytest.raises(ValueError, match='冻结版本'):
        reader.results('job-old', revision='c' * 64)
    assert service['calls'][-1] == ('results', 'job-old', 'b' * 64)
    # A new caller finds the selected reference through persistent metadata.
    assert result_sources.selected(tmp_path) == 'job-old'
    assert Path(source['manifest_path']).is_file()


def cached_source(tmp_path, service):
    workspace = tmp_path / 'original-chat'
    folder = workspace / 'results/job-old'
    data = b'authentic original asset bytes'
    reference = dict(artifact_id='asset-original', sha256=hashlib.sha256(data).hexdigest(),
                     size_bytes=len(data), display_name='geometry/source.npz')
    path = folder / reference['artifact_id'] / 'source.npz'
    path.parent.mkdir(parents=True)
    path.write_bytes(data)
    service['manifest']['artifacts'] = [reference]
    service['detail'].update(workspace_path=str(workspace), result_path=str(folder))
    reader, source = result_sources.open_reference(tmp_path / 'new-chat', {'job_id': 'job-old'})
    return reader, source, reference, path, data


def test_authorized_completed_source_bytes_reused_in_place_without_download(tmp_path, service, monkeypatch):
    from tianix_solver_mcp import native_results
    reader, source, reference, path, data = cached_source(tmp_path, service)
    before = path.stat()
    monkeypatch.setattr(reader._client, 'download_artifact', lambda *_a, **_k: pytest.fail('no duplicate download'), raising=False)
    actual = native_results._asset(reader, reference, tmp_path / 'new-cache', '.npz')
    assert actual == path and source['job_status'] == 'succeeded'
    assert not (tmp_path / 'new-cache').exists()
    assert path.read_bytes() == data and path.stat().st_mtime_ns == before.st_mtime_ns
    # Repeated pose phases need not rehash unchanged verified bytes.
    monkeypatch.setattr(result_sources.hashlib, 'file_digest', lambda *_a: pytest.fail('unchanged asset rehashed'))
    assert reader.local_artifact(reference) == path


def changed_fstat(monkeypatch, adjust):
    original = result_sources.os.fstat
    calls = []
    def value(descriptor):
        actual = original(descriptor)
        fields = {name: getattr(actual, name) for name in
                  ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')}
        calls.append(descriptor)
        fields.update(adjust(len(calls), fields))
        return SimpleNamespace(**fields)
    monkeypatch.setattr(result_sources.os, 'fstat', value)
    return calls


def test_path_and_handle_ctimes_are_checked_in_their_own_stable_domains(tmp_path, service, monkeypatch):
    reader, _, reference, path, data = cached_source(tmp_path, service)
    # Actual Windows 3.13 stat/fstat can disagree on ctime for an unchanged
    # file. Both readings must still be stable, and all identity/data fields
    # must agree. This models that reproducible platform difference.
    changed_fstat(monkeypatch, lambda _n, fields: {'st_ctime_ns': fields['st_ctime_ns'] + 1000000})
    assert reader.local_artifact(reference) == path
    monkeypatch.setattr(result_sources.hashlib, 'file_digest', lambda *_a: pytest.fail('unchanged verified bytes rehashed'))
    assert reader.local_artifact(reference) == path
    assert path.read_bytes() == data


@pytest.mark.parametrize('field', ['st_dev', 'st_ino', 'st_size', 'st_mtime_ns'])
def test_open_handle_must_still_match_path_identity(tmp_path, service, monkeypatch, field):
    reader, _, reference, path, data = cached_source(tmp_path, service)
    changed_fstat(monkeypatch, lambda _n, fields: {field: fields[field] + 1})
    assert reader.local_artifact(reference) is None
    assert path.read_bytes() == data


def test_handle_ctime_change_while_hashing_rejects_reuse(tmp_path, service, monkeypatch):
    reader, _, reference, path, data = cached_source(tmp_path, service)
    changed_fstat(monkeypatch, lambda n, fields: {'st_ctime_ns': fields['st_ctime_ns'] + n * 1000000})
    assert reader.local_artifact(reference) is None
    assert path.read_bytes() == data


def test_new_handle_ctime_rehashes_instead_of_using_only_path_cache(tmp_path, service, monkeypatch):
    reader, _, reference, path, _ = cached_source(tmp_path, service)
    assert reader.local_artifact(reference) == path
    changed_fstat(monkeypatch, lambda _n, fields: {'st_ctime_ns': fields['st_ctime_ns'] + 1000000})
    actual_digest = result_sources.hashlib.file_digest
    calls = []
    def digest(stream, algorithm):
        calls.append(algorithm)
        return actual_digest(stream, algorithm)
    monkeypatch.setattr(result_sources.hashlib, 'file_digest', digest)
    assert reader.local_artifact(reference) == path
    assert calls == ['sha256']


@pytest.mark.parametrize('change', ['sha', 'size', 'missing-size', 'unknown', 'running', 'path', 'content'])
def test_local_reuse_requires_exact_public_identity_size_terminal_state_and_scope(tmp_path, service, change):
    reader, source, reference, path, _ = cached_source(tmp_path, service)
    reference = dict(reference)
    if change == 'sha': reference['sha256'] = 'c' * 64
    elif change == 'size': reference['size_bytes'] += 1
    elif change == 'missing-size': del reader._artifacts[reference['artifact_id']]['size_bytes']
    elif change == 'unknown': reference['artifact_id'] = 'not-published'
    elif change == 'running': source['job_status'] = 'running'
    elif change == 'path': reader._artifacts[reference['artifact_id']]['display_name'] = '..'
    else: path.write_bytes(b'x' * path.stat().st_size)
    assert reader.local_artifact(reference) is None


def test_source_changed_during_hash_falls_back_without_mutating_source(tmp_path, service, monkeypatch):
    reader, _, reference, path, _ = cached_source(tmp_path, service)
    original_digest = result_sources.hashlib.file_digest
    def concurrent_change(stream, algorithm):
        result = original_digest(stream, algorithm)
        stamp = path.stat().st_mtime_ns + 1000000
        result_sources.os.utime(path, ns=(stamp, stamp))
        return result
    monkeypatch.setattr(result_sources.hashlib, 'file_digest', concurrent_change)
    assert reader.local_artifact(reference) is None
    assert path.is_file()


def test_host_local_scope_is_not_taken_from_attachment_or_outside_workspace(tmp_path, service):
    service['detail'].update(workspace_path=str(tmp_path / 'owned'), result_path=str(tmp_path / 'other/results/job-old'))
    reader, _ = result_sources.open_reference(tmp_path, {'job_id': 'job-old'})
    assert reader._local_results is None


def test_changed_original_is_preserved_while_http_download_uses_owned_cache(tmp_path, service, monkeypatch):
    from tianix_solver_mcp import native_results
    reader, _, reference, path, data = cached_source(tmp_path, service)
    changed = b'x' * len(data)
    path.write_bytes(changed)
    calls = []
    def download(key, target, sha256):
        calls.append(key)
        target.write_bytes(data)
    monkeypatch.setattr(reader._client, 'download_artifact', download, raising=False)
    actual = native_results._asset(reader, reference, tmp_path / 'owned-cache', '.npz')
    assert actual != path and actual.read_bytes() == data
    assert path.read_bytes() == changed and calls == [reference['artifact_id']]


def test_read_tools_open_attachment_without_creating_workspace_or_cad_binding(tmp_path, service, monkeypatch):
    attachment = tmp_path / 'attached-manifest.json'
    attachment.write_text(json.dumps(service['manifest']), encoding='utf-8')
    monkeypatch.setattr(integration_tools, '_client', lambda *_: pytest.fail('must not register or adopt a new workspace'))
    value = integration_tools.invoke(tmp_path, 'get_solver_results', {'manifest_path': str(attachment)})
    assert value['ok'] and value['manifest']['job_id'] == 'job-old'
    assert value['result_source']['attachment']['path'] == str(attachment)
    assert not (tmp_path / '.solver-integration/state.json').exists()
    assert not (tmp_path / '.mpm-studio/workflow.json').exists()
    status = integration_tools.invoke(tmp_path, 'get_solver_job', {})
    assert status['finished'] is True and status['result_source']['read_only'] is True


@pytest.mark.parametrize('tool_name', ['open_solver_result', 'show_solver_result'])
def test_open_result_signals_normal_panel_without_claiming_workflow_cad_association(tmp_path, service, monkeypatch, tool_name):
    from tianix_solver_mcp import native_results
    calls = []
    workflow_calls = []
    monkeypatch.setattr(integration_tools, '_client', lambda *_: pytest.fail('unrelated workspace'))
    monkeypatch.setattr(native_results, 'show', lambda root, args, client, job_id:
                        calls.append((job_id, client.source['solver']['version'])) or dict(ok=True))

    class Adapter:
        def workflow(self, route, **kwargs):
            workflow_calls.append((route, kwargs))
            assert Path(result_sources._path(tmp_path, kwargs['jobId'])).is_file()

    result = integration_tools.invoke(tmp_path, tool_name, {'job_id': 'job-old'}, Adapter())
    assert result['ok'] and calls == [('job-old', '2.0.0')]
    assert workflow_calls == [('/show-native-result', dict(jobId='job-old'))]
    assert result['result_source']['geometry_association'] == 'unbound'
    assert not (tmp_path / '.solver-integration/state.json').exists()
    monkeypatch.setattr(integration_tools, '_client', lambda *_: (object(), {}))
    with pytest.raises(ValueError, match='不属于'):
        integration_tools.invoke(tmp_path, 'cancel_solver_job', {'job_id': 'job-old'})
    with pytest.raises(ValueError, match='校验'):
        integration_tools.invoke(tmp_path, 'submit_solver_job', {'validation_id': 'job-old'})


@pytest.mark.parametrize('which', ['job', 'solver', 'profile', 'input_digest', 'revision', 'frozen_profile'])
def test_conflicting_attached_or_public_identities_never_create_a_reference(tmp_path, service, which):
    attachment = copy.deepcopy(service['manifest'])
    if which == 'job':
        attachment['job_id'] = 'another-job'
    elif which == 'solver':
        service['manifest']['provenance']['solver'] = dict(service['job']['solver'], version='2.1.0')
    elif which == 'profile':
        service['manifest']['provenance']['profile'] = dict(service['frozen']['profile'], version='2.1.0')
    elif which == 'input_digest':
        service['manifest']['provenance']['input_digest'] = 'c' * 64
    elif which == 'revision':
        service['manifest']['revision'] = 'c' * 64
    else:
        service['frozen']['profile'] = dict(service['frozen']['profile'], version='2.1.0')
    path = tmp_path / 'attachment.json'
    path.write_text(json.dumps(attachment), encoding='utf-8')
    with pytest.raises(ValueError):
        result_sources.open_reference(tmp_path, {'job_id': 'job-old', 'manifest_path': str(path)})
    assert result_sources.selected(tmp_path) is None
    assert not (tmp_path / '.solver-integration/state.json').exists()


def test_empty_reader_does_not_register_or_suggest_a_submission(tmp_path, monkeypatch):
    monkeypatch.setattr(integration_tools, '_client', lambda *_: pytest.fail('workspace registration'))
    with pytest.raises(ValueError, match='无需提交'):
        integration_tools.invoke(tmp_path, 'get_solver_results', {})


def test_attachment_frozen_identity_is_checked_not_silently_replaced(tmp_path, service):
    attachment = copy.deepcopy(service['manifest'])
    attachment['provenance']['profile']['version'] = '2.1.0'
    path = tmp_path / 'conflicting-manifest.json'
    path.write_text(json.dumps(attachment), encoding='utf-8')
    with pytest.raises(ValueError, match='来源不一致'):
        result_sources.open_reference(tmp_path, {'manifest_path': str(path)})
    assert result_sources.selected(tmp_path) is None


def test_public_permission_failure_is_not_replaced_by_attachment_or_local_state(tmp_path, service, monkeypatch):
    from tianix_solver_sdk.integration import SolverIntegrationError

    class Denied:
        def __init__(self, *_):
            pass

        def job_detail(self, _):
            raise SolverIntegrationError(403, {'code': 'ACCESS_DENIED', 'message': 'not authorized'})

    monkeypatch.setattr(result_sources, 'SolverApiClient', Denied)
    with pytest.raises(SolverIntegrationError) as error:
        result_sources.open_reference(tmp_path, {'job_id': 'job-old'})
    assert error.value.status == 403
    assert result_sources.selected(tmp_path) is None


def test_reader_pins_persisted_revision_and_rejects_a_later_changed_manifest(tmp_path, service):
    result_sources.open_reference(tmp_path, {'job_id': 'job-old'})
    service['manifest']['revision'] = 'd' * 64
    with pytest.raises(ValueError, match='版本'):
        result_sources.open_reference(tmp_path, {})
    assert ('results', 'job-old', 'b' * 64) in service['calls']
