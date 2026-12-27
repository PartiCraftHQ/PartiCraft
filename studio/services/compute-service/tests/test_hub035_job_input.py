"""Only expose the validated, project-local input of the requested public job."""
import hashlib
import json
import os
import subprocess

import pytest

from tianix_compute.protocol_gateway import ProtocolGateway
from tianix_solver_sdk.integration import SolverIntegrationError


@pytest.fixture
def receipt(tmp_path):
    gateway = ProtocolGateway(tmp_path / 'gateway', 'http://127.0.0.1:18788', '')
    gateway.client = lambda *a, **kw: pytest.fail('unexpected upstream request')
    root = tmp_path.resolve() / '工程'
    state_path = root / '.solver-integration' / 'state.json'
    target = state_path.parent / 'validations' / 'v' / 'resolved_input.json'
    target.parent.mkdir(parents=True)
    target.write_bytes(json.dumps(dict(document=dict(parameters=dict(name='soil'), assets=[]),
                                       asset_bindings=[])).encode())
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    ref = dict(artifact_id='frozen', sha256=digest)
    frozen = dict(validation_id='v', input_digest=digest, resolved_input=ref)
    state = dict(workspace_id='ws', jobs={'job-a': dict(validation_id='v')},
                 validations={'v': dict(frozen_input=frozen, resolved_input_path=str(target))})
    state_path.write_text(json.dumps(state), encoding='utf8')
    gateway.observe('POST', '/solver/v1/workspaces', dict(local_directory=str(root)), dict(workspace_id='ws'))
    gateway.observe('POST', '/solver/v1/validations', dict(workspace_id='ws'), dict(frozen, status='valid'))
    gateway.observe('POST', '/solver/v1/jobs', {}, dict(
        job_id='job-a', workspace_id='ws', validation_id='v', input_digest=digest,
        solver=dict(id='mpm.unified.implicit', version='1'), status='succeeded',
        created_at='2026-12-12T00:00:00Z', input_path='/internal/job', source_path='/internal/source'))
    return gateway, state_path, target


def test_only_detail_reads_existing_project_input(receipt, monkeypatch):
    gateway, _, target = receipt
    with monkeypatch.context() as patch:
        patch.setattr(gateway, '_verified_input_path', lambda *a: pytest.fail('list read snapshot'))
        row, = gateway.jobs({})['jobs']
        assert not row.get('input_path') and not row.get('source_path')
    detail = gateway.detail('job-a', 'ws')
    assert detail['input_path'] == str(target)
    assert not detail.get('source_path')
    assert '/internal/' not in json.dumps(detail)
    with pytest.raises(SolverIntegrationError) as exc:
        gateway.detail('job-a', 'another')
    assert exc.value.status == 403
    target.write_bytes(b'edited')
    assert not gateway.detail('job-a', 'ws').get('input_path')
    assert target.read_bytes() == b'edited'
    target.unlink()
    assert not gateway.detail('job-a', 'ws').get('input_path')
    assert not target.exists()


@pytest.mark.parametrize('problem', ['project', 'job', 'validation', 'digest', 'artifact', 'outside', 'link',
                                     'missing_state', 'broken_state', 'foreign_validation', 'wrong_digest',
                                     'root_link', 'workspace_record'])
def test_unbound_input_is_unavailable(receipt, tmp_path, problem):
    gateway, path, target = receipt
    state = json.loads(path.read_text(encoding='utf8'))
    entry = state['validations']['v']
    if problem == 'project':
        state['workspace_id'] = 'other'
    elif problem == 'job':
        state['jobs']['job-a']['validation_id'] = 'other'
    elif problem == 'validation':
        entry['frozen_input']['validation_id'] = 'other'
    elif problem == 'digest':
        entry['frozen_input']['input_digest'] = '0' * 64
    elif problem == 'artifact':
        entry['frozen_input']['resolved_input']['artifact_id'] = 'other'
    elif problem in ('outside', 'link', 'root_link'):
        outside = tmp_path / 'another'
        outside.mkdir()
        (outside / target.name).write_bytes(target.read_bytes())
        if problem != 'outside':
            link = tmp_path / 'root-alias' if problem == 'root_link' else path.parent / 'alias'
            destination = path.parent.parent if problem == 'root_link' else outside
            if os.name == 'nt':
                subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(destination)],
                               check=True, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            else:
                link.symlink_to(destination, target_is_directory=True)
            outside = link
        if problem == 'root_link':
            gateway.index['workspaces']['ws']['local_directory'] = str(link)
            entry['resolved_input_path'] = str(target.relative_to(destination))
        else:
            entry['resolved_input_path'] = str(outside / target.name)
    elif problem == 'workspace_record':
        gateway.index['workspaces']['ws']['workspace_id'] = 'other'
    elif problem == 'foreign_validation':
        gateway.index['validations']['v']['workspace_id'] = 'other'
    elif problem == 'wrong_digest':
        gateway.index['jobs']['job-a']['response']['input_digest'] = '0' * 64
    path.write_text(json.dumps(state), encoding='utf8')
    if problem == 'missing_state':
        path.unlink()
    elif problem == 'broken_state':
        path.write_bytes(b'{')
    detail = gateway.detail('job-a', 'ws')
    assert not detail.get('input_path')
    if problem in ('foreign_validation', 'wrong_digest'):
        assert detail['resolved_input'] is None
