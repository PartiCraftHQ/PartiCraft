"""The frozen input, the committed result and the requested viewport must agree."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

from particraft_cad import preprocess
from particraft_cad.errors import CadError
from tianix_solver_mcp import discretization, input_preview, integration_tools as tools, precision_cad
from tianix_solver_mcp.full_results import UNIFIED_SOLVER


def read(path):
    return json.loads(path.read_bytes())


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def freeze(root, vid, *, assets=None, initial=None):
    params = dict(grid=dict(kind='octree', cells=[2, 1, 1], lengths_m=[1, 1, 1], max_level=0),
                  fluid=dict(initial=initial or dict(kind='box', bounds_m=[0, 0, 0, 1, 1, 1], npp_cell=8)))
    solver = dict(id=UNIFIED_SOLVER)
    doc = dict(parameters=params, assets=assets or [])
    path = root / 'inputs' / (vid + '.json')
    tools.atomic_json(path, dict(document=doc, solver=solver))
    raw = json.dumps(doc, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()
    frozen = dict(validation_id=vid, document_sha256=hashlib.sha256(raw).hexdigest(), solver=solver, assets=doc['assets'])
    state = tools._load(root)
    state.update(validation_id=vid, workspace_id='test')
    state.setdefault('validations', {})[vid] = dict(input_path=str(path), frozen_input=frozen, solver=solver)
    state.setdefault('jobs', {})['job-' + vid] = dict(validation_id=vid)
    tools._save(root, state)


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(precision_cad, 'available', lambda: True)
    freeze(tmp_path, 'one')
    view = tools._register_input_view(tmp_path, 'one', UNIFIED_SOLVER)
    request = tmp_path / '.particraft/precision-cad/view-request.json'
    tools.atomic_json(request, {'nonce': 'prior', 'manifest_path': 'existing'})
    return tmp_path, tools._preview_receipt(tmp_path, 'one'), tmp_path / view['manifest_path'], request


def legacy(receipt, path, defect='unversioned'):
    view, manifest = read(receipt), read(path)
    positions = path.with_name('positions.npy')
    if defect in ('unversioned', 'resigned', 'bytes'):
        np.save(positions, np.load(positions) + 1)
        if defect != 'bytes':
            manifest['artifact_identity'][positions.name]['sha256'] = digest(positions)
    if defect == 'unversioned':
        for item in (view, manifest):
            item.pop('preview_algorithm_version', None)
    elif defect == 'algorithm':
        manifest['preview_algorithm_version'] = 'old'
    elif defect == 'identity':
        manifest['source']['input_sha256'] = '0' * 64
    elif defect == 'receipt':
        view['validation_id'] = 'other'
    elif defect == 'alias':
        manifest['particles']['positions'] = 'x_nodes.npy'
    elif defect == 'missing':
        path.with_name('octree_leaf_level.npy').unlink()
    elif defect == 'digest':
        view['manifest_sha256'] = '1' * 64
    elif defect == 'corrupt':
        receipt.write_bytes(b'{')
        return
    tools.atomic_json(path, manifest)
    if defect != 'digest':
        view['manifest_sha256'] = digest(path)
    tools.atomic_json(receipt, view)


@pytest.mark.parametrize('defect', ['unversioned', 'algorithm', 'identity', 'resigned', 'bytes',
                                    'receipt', 'alias', 'missing', 'digest', 'corrupt'])
@pytest.mark.parametrize('show', [True, False])
def test_reopen_specific_validation_and_reuse(project, monkeypatch, defect, show):
    root, receipt, path, request = project
    original = np.load(path.with_name('positions.npy'))
    legacy(receipt, path, defect)
    old = digest(path)
    freeze(root, 'two')
    other = tools._register_input_view(root, 'two', UNIFIED_SOLVER)
    state = tools._load(root)
    if show:
        result = tools.invoke(root, 'show_solver_input_preview', dict(job_id='job-one', layers=dict(fluid_particles=True)))
    else:
        result = discretization.view_selection(root, dict(identity='validation-one', layer='particles'))
    new = root / result['manifest_path']
    assert result['ok'] and new != path and new != root / other['manifest_path']
    assert digest(path) == old and tools._load(root) == state
    assert (root / read(request)['manifest_path'] == new) if show else (read(request)['nonce'] == 'prior')
    assert read(receipt)['manifest_sha256'] == digest(new)
    assert read(receipt)['preview_algorithm_version'] == read(new)['preview_algorithm_version']
    assert 'view_request' not in read(receipt)
    np.testing.assert_array_equal(original, np.load(new.with_name('positions.npy')))
    monkeypatch.setattr(input_preview, 'build', lambda *a, **kw: pytest.fail('valid cache miss'))
    before = request.read_bytes()
    hit = tools._show_input_preview(root, dict(validation_id='one'), show=False)
    assert hit['ok'] and root / hit['manifest_path'] == new and request.read_bytes() == before
    assert new in [root / d['manifest_path'] for d in preprocess.published_datasets(root, {})]


@pytest.mark.parametrize('defect', ['document', 'assets', 'identity', 'effective', 'no_frozen'])
def test_unverifiable_input_is_not_a_cache_hit(project, defect):
    root, receipt, _, request = project
    state = tools._load(root)
    record = state['validations']['one']
    frozen = record['frozen_input']
    if defect == 'document':
        Path(record['input_path']).unlink()
    elif defect == 'assets':
        frozen['assets'] = [dict(role='water', artifact_id='wrong', sha256='a' * 64)]
    elif defect == 'identity':
        frozen['validation_id'] = 'two'
    elif defect == 'effective':
        frozen['effective_parameters'] = dict(artifact_id='lost', sha256='f' * 64)
    else:
        del record['frozen_input']
    tools._save(root, state)
    before = receipt.read_bytes(), request.read_bytes()
    with pytest.raises(ValueError, match='重新校验'):
        tools._show_input_preview(root, {'validation_id': 'one'})
    assert before == (receipt.read_bytes(), request.read_bytes())


def test_stale_cad_and_explicit_manifest_cannot_bypass_receipt(project):
    root, receipt, path, request = project
    legacy(receipt, path)
    assert not preprocess.published_datasets(root, {})
    with pytest.raises(CadError):
        preprocess._preview(root, dict(document_id=preprocess.SOLVER_INPUT_DOCUMENT_ID, manifest_path=str(path)))
    with pytest.raises(ValueError):
        discretization.show(root, dict(manifest_path=str(path)))
    assert read(request)['nonce'] == 'prior'


def test_failed_publish_never_selects_uncommitted_files(project, monkeypatch):
    root, receipt, path, request = project
    legacy(receipt, path)
    before = receipt.read_bytes(), request.read_bytes()
    write = tools.atomic_json

    def fail(target, value, **kw):
        if target == receipt:
            raise OSError('cannot commit')
        write(target, value, **kw)

    monkeypatch.setattr(tools, 'atomic_json', fail)
    with pytest.raises(OSError, match='cannot commit'):
        tools._show_input_preview(root, {})
    assert before == (receipt.read_bytes(), request.read_bytes())
    assert not preprocess.published_datasets(root, {})


def test_concurrent_reopen_publishes_one_result(project):
    root, receipt, path, _ = project
    legacy(receipt, path)
    with ThreadPoolExecutor(max_workers=4) as pool:
        out = list(pool.map(lambda show: tools._show_input_preview(root, {}, show=show), [False, True] * 3))
    assert {root / v['manifest_path'] for v in out} == {root / read(receipt)['manifest_path']} != {path}
    assert len(list((root / 'discretization').glob('input-*/manifest.json'))) == 2


@pytest.mark.parametrize('defect', ['asset', 'unbound', 'during_build', 'failed_show'])
def test_failed_regeneration_does_not_replace_existing_view(project, monkeypatch, defect):
    root, receipt, path, request = project
    legacy(receipt, path)
    before = receipt.read_bytes(), request.read_bytes()
    asset = root / 'input.npz'
    np.savez(asset, positions=[[.1, .2, .3]])
    a = dict(artifact_id='dist', role='water', sha256=digest(asset))
    ref = str(asset) if defect == 'unbound' else 'asset:water'
    freeze(root, 'one', assets=[a], initial=dict(kind='distribution', file=ref))
    state = tools._load(root)
    state['asset_sources'] = {'dist': dict(a, path=str(asset))}
    tools._save(root, state)
    if defect == 'asset':
        np.savez(asset, positions=[[.2, .2, .3]])
        frozen = root / '.solver-integration/validations/one/assets' / (a['sha256'] + '.npz')
        frozen.parent.mkdir(parents=True)
        frozen.write_bytes(b'broken')
        class BadSource:
            def download_artifact(self, aid, path, sha):
                path.write_bytes(b'wrong')
        monkeypatch.setattr(tools, '_client', lambda root: (BadSource(), state))
    elif defect == 'during_build':
        build = input_preview.build
        def replace(*args, **kwargs):
            result = build(*args, **kwargs)
            (root / 'inputs/one.json').write_bytes(b'{}')
            return result
        monkeypatch.setattr(input_preview, 'build', replace)
    elif defect == 'failed_show':
        monkeypatch.setattr(discretization, 'show', lambda *a, **kw: dict(ok=False, error='display failed'))
    with pytest.raises(ValueError, match='重新校验|display failed'):
        tools._show_input_preview(root, {})
    assert before == (receipt.read_bytes(), request.read_bytes())
    assert not preprocess.published_datasets(root, {})
    if defect == 'asset':
        assert frozen.read_bytes() == b'broken'
    assert list((root / 'discretization').glob('input-*/manifest.json')) == [path]


def test_wrong_job_never_falls_back_to_current(project):
    root, _, _, request = project
    with pytest.raises(ValueError, match='作业'):
        tools._show_input_preview(root, dict(job_id='unknown'))
    assert read(request)['nonce'] == 'prior'


def test_relocated_asset_is_read_from_verified_copy_and_reused_offline(tmp_path, monkeypatch):
    source = tmp_path / 'water.npz'
    np.savez(source, positions=[[.1, .2, .3]])
    a = dict(artifact_id='dist', role='water', sha256=digest(source))
    freeze(tmp_path, 'old', assets=[a], initial=dict(kind='distribution', file='asset:water'))
    frozen = tmp_path / '.solver-integration/validations/old/assets' / (a['sha256'] + '.npz')
    frozen.parent.mkdir(parents=True)
    source.rename(frozen)
    monkeypatch.setattr(tools, '_client', lambda *_: pytest.fail('unexpected download'))
    view = tools._show_input_preview(tmp_path, {}, show=False)
    path = tmp_path / view['manifest_path']
    assert read(path)['source']['input_sha256'] == view['preview_binding']['input_sha256']
    np.testing.assert_allclose(np.load(path.with_name('positions.npy')), [[.1, .2, .3]])
    frozen.rename(source)
    assert tools._show_input_preview(tmp_path, {}, show=False) == view


def test_old_cad_product_is_independent_of_solver_receipts(project):
    root, receipt, path, _ = project
    legacy(receipt, path)
    product = root / 'models/discretization-standalone'
    product.mkdir(parents=True)
    relative = 'models/discretization-standalone/manifest.json'
    tools.atomic_json(product / 'manifest.json', {})
    tools.atomic_json(product / 'receipt.json', dict(
        arguments=dict(document_id='cad', revision=1, action='discretize_model'),
        result=dict(source=dict(provider='particraft', document_id='cad', revision=1),
                    manifest=relative, grid=dict(cell_count=1))))
    assert [d['manifest_path'] for d in preprocess.published_datasets(root, {'cad': dict(head=1)})] == [relative]


def seed_notice(message, **fields):
    return dict(code='SEED_GEOMETRY_UNVERIFIED', severity='warning', message=message,
                pointer='/document/parameters/fluid/regions', hint='Recheck particle geometry at initialization.',
                **fields)


def set_warnings(root, notices):
    state = tools._load(root)
    state['validations']['one']['frozen_input']['warnings'] = notices
    tools._save(root, state)


def test_seed_warnings_follow_only_the_frozen_validation(project, monkeypatch):
    root, receipt, old_path, request = project
    old = digest(old_path)
    first = seed_notice('fluid.regions inspection covers the first seed only. Runtime adaptation can rebuild the tree.')
    cut = seed_notice('fluid.regions inspection covers the seed before rigid cuts. The retained count requires the live mesh.')
    incomplete = seed_notice('fluid.regions initial count and spatial velocity checks incomplete.')
    notices = [first, cut, incomplete, dict(first, scope='other')]
    set_warnings(root, [*notices, first, dict(first, severity='error'), dict(first, code='UNKNOWN_WARNING')])
    freeze(root, 'two')
    state = tools._load(root)
    state['last_validation'] = dict(validation_id='two', warnings=[seed_notice('unrelated')])
    tools._save(root, state)
    assert not preprocess.published_datasets(root, {})
    with pytest.raises(CadError):
        preprocess._preview(root, dict(document_id=preprocess.SOLVER_INPUT_DOCUMENT_ID, manifest_path=str(old_path)))
    assert 'warnings' not in tools._show_input_preview(root, {}, show=False)
    from particraft_preprocessing import octree_preview
    build = octree_preview.build_octree_from_unified_spec

    def with_local_warning(*args, **kwargs):
        kwargs['warnings'].append('local preview warning')
        return build(*args, **kwargs)

    monkeypatch.setattr(octree_preview, 'build_octree_from_unified_spec', with_local_warning)
    view = tools._show_input_preview(root, dict(job_id='job-one'), show=False)
    path = root / view['manifest_path']
    assert path != old_path and digest(old_path) == old and read(request)['nonce'] == 'prior'
    assert read(receipt) == view and view['warnings'] == notices
    assert view['preview_warnings'] == ['local preview warning']
    assert read(path)['warnings'] == ['local preview warning', *notices]
    assert tools._load(root) == state
    np.testing.assert_array_equal(np.load(path.with_name('positions.npy')), np.load(old_path.with_name('positions.npy')))
    monkeypatch.setattr(input_preview, 'build', lambda *a, **kw: pytest.fail('cache miss'))
    shown = tools.invoke(root, 'show_solver_input_preview', dict(validation_id='one'))
    assert shown['displayed'] and shown['warnings'] == notices and cut['message'] in shown['summary']
    assert 'local preview warning' in shown['summary']
    assert discretization.view_selection(root, dict(identity='validation-one', layer='grid'))['warnings'] == notices
    for metadata_only in (False, True):
        payload = preprocess._preview(root, dict(document_id=preprocess.SOLVER_INPUT_DOCUMENT_ID,
                                      manifest_path=str(path), metadata_only=metadata_only))['preview']
        assert payload['warnings'] == notices


def test_verified_engineering_warnings_survive_publish_reopen_and_preview(project):
    root, receipt, _, _ = project
    codes = ('SEED_GEOMETRY_UNVERIFIED', 'THIN_PART_UNDER_RESOLVED', 'RESOURCE_ESTIMATE_UNCERTAIN',
             'PORT_UNDER_RESOLVED', 'RIGID_OUTSIDE_DOMAIN', 'OUTPUT_OPTION_UNAVAILABLE', 'LEGACY_PRE_V1_MIGRATED')
    notices = [dict(code=code, severity='warning', path=f'/parts/{i}', message=f'检查部件 {i}', hint='复核参数')
               for i, code in enumerate(codes)]
    set_warnings(root, [*notices, notices[0], dict(notices[1], severity='error'), dict(notices[2], code=[])])
    view = tools._register_input_view(root, 'one', UNIFIED_SOLVER)
    assert view['warnings'] == read(receipt)['warnings'] == notices
    assert tools._register_input_view(root, 'one', UNIFIED_SOLVER) == view
    for metadata_only in (True, False):
        request = dict(document_id=preprocess.SOLVER_INPUT_DOCUMENT_ID, manifest_path=view['manifest_path'],
                       metadata_only=metadata_only)
        assert preprocess._preview(root, request)['preview']['warnings'] == notices


def test_old_card_without_evidence_reuses_cache_and_cannot_borrow_warnings(project, monkeypatch):
    root, receipt, path, _ = project
    state = tools._load(root)
    state['last_validation'] = dict(validation_id='one', input_digest='different', warnings=[seed_notice('foreign')])
    tools._save(root, state)
    set_warnings(root, ['SEED_GEOMETRY_UNVERIFIED truncated...', dict(code='WORKER_WARNING')])
    monkeypatch.setattr(input_preview, 'build', lambda *a, **kw: pytest.fail('unnecessary regeneration'))
    view = tools._show_input_preview(root, dict(job_id='job-one'), show=False)
    assert view == read(receipt) and path == root / view['manifest_path'] and 'warnings' not in view


def test_changed_warning_invalidates_only_its_own_receipt_and_not_another_project(project):
    root, _, _, _ = project
    other = root / 'other'
    freeze(other, 'one')
    for directory in (root, other):
        set_warnings(directory, [seed_notice(directory.name)])
    old = tools._show_input_preview(root, {}, show=False)
    foreign = tools._show_input_preview(other, {}, show=False)
    assert foreign['warnings'] != old['warnings']
    assert foreign['preview_binding']['project_sha256'] != old['preview_binding']['project_sha256']
    set_warnings(root, [seed_notice('replacement')])
    fresh = tools._show_input_preview(root, {}, show=False)
    assert fresh['manifest_path'] != old['manifest_path'] and fresh['warnings'] == [seed_notice('replacement')]
    assert tools._show_input_preview(other, {}, show=False) == foreign
    set_warnings(root, [])
    assert 'warnings' not in tools._show_input_preview(root, {}, show=False)


@pytest.mark.parametrize('bad', ['workspace', 'revision', 'job', 'digest', 'build'])
def test_wrong_warning_identity_never_publishes(project, bad):
    root, receipt, _, request = project
    set_warnings(root, [seed_notice('valid only for original input')])
    state = tools._load(root)
    record = state['validations']['one']
    frozen = record['frozen_input']
    path = Path(record['input_path'])
    envelope = read(path)
    if bad == 'workspace':
        envelope['workspace_id'] = 'elsewhere'
    elif bad == 'revision':
        frozen['descriptor_revision'] = 'wrong'
        envelope['solver']['descriptor_revision'] = 'original'
    elif bad == 'job':
        state['jobs']['job-one']['job_id'] = 'other'
    elif bad == 'digest':
        frozen.update(input_digest='a' * 64, resolved_input=dict(sha256='b' * 64))
    else:
        frozen['solver']['build'] = 'wrong'
        envelope['solver']['build'] = 'original'
    tools.atomic_json(path, envelope)
    tools._save(root, state)
    before = receipt.read_bytes(), request.read_bytes()
    with pytest.raises(ValueError):
        tools._show_input_preview(root, dict(job_id='job-one'))
    assert before == (receipt.read_bytes(), request.read_bytes())


def test_verified_effective_warnings_survive_missing_card_and_reject_modified_asset(project):
    root, receipt, _, request = project
    state = tools._load(root)
    record = state['validations']['one']
    notice = seed_notice('first seed only')
    other = seed_notice('another scope')
    data = read(Path(record['input_path']))['document']
    effective = root / 'effective.json'
    tools.atomic_json(effective, dict(data, warnings=[notice], issues=[notice, other]))
    record['effective_parameters_path'] = str(effective)
    record['frozen_input']['effective_parameters'] = dict(sha256=digest(effective))
    tools._save(root, state)
    view = tools._show_input_preview(root, {}, show=False)
    assert view['warnings'] == [notice, other]
    before = receipt.read_bytes(), request.read_bytes()
    tools.atomic_json(effective, dict(data, warnings=[seed_notice('other project')]))
    with pytest.raises(ValueError):
        tools._show_input_preview(root, {})
    assert before == (receipt.read_bytes(), request.read_bytes())


def test_warning_job_snapshot_cannot_be_relinked(project):
    root, _, _, _ = project
    set_warnings(root, [seed_notice('first seed only')])
    snapshot = tools.engineering.bind_job(root, 'job-one', 'one')['snapshot']
    state = tools._load(root)
    job = state['jobs']['job-one']
    job['engineering_snapshot_sha256'] = snapshot['snapshot_sha256']
    tools._save(root, state)
    assert tools._show_input_preview(root, dict(job_id='job-one'), show=False)['warnings']
    freeze(root, 'two')
    state = tools._load(root)
    state['jobs']['job-one']['validation_id'] = 'two'
    tools._save(root, state)
    with pytest.raises(ValueError):
        tools._show_input_preview(root, dict(job_id='job-one'), show=False)
    assert not tools._preview_receipt(root, 'two').exists()


def test_re_signed_receipt_cannot_drop_warnings(project):
    root, receipt, _, _ = project
    notice = seed_notice('only in validation')
    set_warnings(root, [notice])
    view = tools._show_input_preview(root, {}, show=False)
    del view['warnings'], view['receipt_sha256']
    view['receipt_sha256'] = tools.preview_cache.digest(view)
    tools.atomic_json(receipt, view)
    assert not preprocess.published_datasets(root, {})
    assert tools._show_input_preview(root, {}, show=False)['warnings'] == [notice]


def test_cad_diagnostics_rebuild_without_changing_input_or_particles(project):
    root, receipt, old, _ = project
    state = tools._load(root)
    frozen = state['validations']['one']['frozen_input']
    notice = seed_notice('seed check')
    frozen['warnings'] = [notice]
    diag = frozen['cad_diagnostics'] = dict(unsampled_solid_count=2, no_candidate_solid_count=1)
    tools._save(root, state)
    view = tools._show_input_preview(root, {}, show=False)
    path = root / view['manifest_path']
    assert path != old and view['cad_diagnostics'] == diag and view['warnings'] == [notice]
    assert read(path)['source']['input_sha256'] == read(old)['source']['input_sha256']
    assert digest(path.with_name('positions.npy')) == digest(old.with_name('positions.npy'))
    for metadata in (True, False):
        preview = preprocess._preview(root, dict(document_id=preprocess.SOLVER_INPUT_DOCUMENT_ID,
                                      manifest_path=str(path), metadata_only=metadata))['preview']
        assert preview['cad_diagnostics'] == diag and preview['warnings'] == [notice]
    assert discretization.show(root, dict(manifest_path=str(path)))['cad_diagnostics'] == diag
    assert tools._show_input_preview(root, {}, show=False) == view
    tools.atomic_json(receipt, dict(view, cad_diagnostics={}))
    rebuilt = tools._show_input_preview(root, {}, show=False)
    assert rebuilt['cad_diagnostics'] == diag and rebuilt['manifest_path'] != view['manifest_path']
    frozen['cad_diagnostics'] = dict(unsampled_solid_count=0)
    tools._save(root, state)
    assert tools._show_input_preview(root, {}, show=False)['cad_diagnostics'] == frozen['cad_diagnostics']


def test_seed_warning_cannot_come_from_raw_document(project):
    root, _, _, _ = project
    state = tools._load(root)
    record = state['validations']['one']
    path = Path(record['input_path'])
    envelope = read(path)
    envelope['document']['warnings'] = [seed_notice('unvalidated document field')]
    record['frozen_input']['document_sha256'] = tools.preview_cache.digest(envelope['document'])
    tools.atomic_json(path, envelope)
    tools._save(root, state)
    assert 'warnings' not in tools._show_input_preview(root, {}, show=False)
