import copy
import hashlib
import json
from pathlib import Path

import pytest
import numpy as np

from tianix_solver_mcp import engineering as engineering


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')


@pytest.fixture
def scene(tmp_path):
    # Metadata fixture only; no CAD scripts, simulations or tutorial execution.
    feature = dict(name='WaterColumn', label='初始水柱', shape_fingerprint='a' * 64,
                   placement=dict(base=[0, 0, 0], rotation=[0, 0, 0, 1]), visible=True)
    document = dict(revision=1, active_document='DamBreakTank', documents=[dict(name='DamBreakTank',
                    label='溃坝水槽', path='models/水槽.FCStd', sha256='b' * 64, features=[feature])])
    target = tmp_path / '.particraft/geometry/providers/native-one/document.json'
    write(target, document)
    return tmp_path, document, target


def register(root):
    return engineering.register_analysis(root, dict(label='纯水体溃坝', source_geometry=[
        dict(document='DamBreakTank', objects=['WaterColumn'])]))['analysis_id']


def envelope():
    return dict(solver=dict(id='mpm.partitioned.solid-water', version='2.0.0'), profile=dict(id='mpm.explicit'),
                document=dict(parameters={'grid': {'spacing': .01}, 'solver': {'dt': .001, 'time': 1.0},
                                          'water': {'enabled': True, 'particles_per_axis': [2, 2, 2]}}))


@pytest.mark.parametrize('state', ['live', 'frozen', 'mixed', 'moved', 'renamed',
                                  'wrong-file', 'restored-name', 'save-as'])
def test_saved_discrete_freshness_uses_complete_path_bound_identity_sets(tmp_path, state):
    names = ['First', 'Second']
    pose = dict(base=[0, 0, 0], rotation=[0, 0, 0, 1])
    live = {n: dict(shape_fingerprint='live-' + n, placement=pose) for n in names}
    frozen = {n: dict(shape_fingerprint='saved-' + n, placement=pose) for n in names}
    source = dict(document='OriginalName', path=str(tmp_path / 'model.FCStd'), objects=names,
        sha256='saved-file-sha', geometry_signature='live-set-signature', geometry_identities=live,
        frozen_geometry_identities=frozen, shape_fingerprints={n:'saved-'+n for n in names})
    source['native_snapshot_binding'] = dict(schema='particraft-native-snapshot-binding/v1',
        saved_current=True, verified_frozen_identity=True, document=source['document'], path=source['path'],
        objects=names, document_sha256=source['sha256'], geometry_identities=live,
        geometry_signature=source['geometry_signature'])
    features = []
    for index, name in enumerate(names):
        use_saved = state in ('frozen', 'restored-name') or state == 'mixed' and index == 1
        features.append(dict(name='DifferentName' if state=='renamed' and index==0 else name,
            shape_fingerprint=('saved-' if use_saved else 'live-')+name,
            placement=dict(base=[1 if state=='moved' else 0, 0, 0], rotation=[0, 0, 0, 1])))
    document = dict(documents=[dict(name='model' if state in ('restored-name','save-as') else 'OriginalName',
        path=str(tmp_path / ('other.FCStd' if state in ('wrong-file','save-as') else 'model.FCStd')),
        features=features)])
    status, _ = engineering._discrete_geometry_freshness(tmp_path, source, document)
    expected = 'current' if state in ('live','frozen','restored-name') else 'unknown' if state=='save-as' else 'stale'
    assert status == expected


def test_global_native_sources_notice_parent_motion_and_legacy_sources_keep_local_frame(scene):
    root, document, _ = scene
    legacy = engineering.geometry_sources(root,[dict(document='DamBreakTank',objects=['WaterColumn'])],document)
    feature=document['documents'][0]['features'][0]
    feature['global_placement']=dict(base=[100,200,300],rotation=[0,0,0,1])
    current=copy.deepcopy(engineering.geometry_sources(root,[dict(document='DamBreakTank',objects=['WaterColumn'])],document))
    assert current[0]['placement_basis']=='global'
    assert current[0]['identities']['WaterColumn']['placement']['base']==[100,200,300]
    feature['global_placement']['base'][0]+=1
    assert engineering._source_freshness(root,current,document)[0]=='stale'
    assert engineering._source_freshness(root,legacy,document)[0]=='current'


@pytest.mark.parametrize('change', [None, 'shape', 'placement', 'deleted'])
def test_restored_name_keeps_exact_file_ownership_and_independent_freshness(scene, change):
    root, document, path = scene
    manifest_path = standalone_manifest(root, 'restored', particles=True)
    manifest = engineering._read(manifest_path)
    manifest['source']['path'] = document['documents'][0]['path']
    manifest['source']['geometry_signature'] = engineering.geometry_sources(root,
        [dict(document='DamBreakTank', objects=['WaterColumn'])], document)[0]['signature']
    write(manifest_path, manifest)
    result = engineering.register_analysis(root, dict(label='真实保存来源',
        source_geometry=[dict(document='DamBreakTank', objects=['WaterColumn'])],
        relations=[dict(label='来源对象', kind='geometry',
                        source_geometry=[dict(document='DamBreakTank', objects=['WaterColumn'])])],
        discretization_manifests=[str(manifest_path)]))
    analysis_path = root / '.particraft/engineering/analyses' / (result['analysis_id'] + '.json')
    protected = {p: p.read_bytes() for p in (analysis_path, manifest_path)}
    document['documents'][0]['name'] = 'SavedFileName'
    document['active_document'] = 'SavedFileName'
    document['restored_document_names'] = {'DamBreakTank': 'SavedFileName'}
    feature = document['documents'][0]['features'][0]
    if change == 'shape':
        feature['shape_fingerprint'] = 'c' * 64
    elif change == 'placement':
        feature['placement']['base'][0] = 3
    elif change == 'deleted':
        document['documents'][0]['features'] = []
    write(path, document)
    tree = engineering.reconcile(root)
    statuses = {n['kind']: n['status'] for n in tree['nodes'] if n['kind'] in ('analysis', 'relation', 'particles')}
    assert statuses == dict.fromkeys(('analysis', 'relation', 'particles'), 'current' if change is None else 'stale')
    relation = next(n for n in tree['nodes'] if n['kind'] == 'relation')
    particles = next(n for n in tree['nodes'] if n['kind'] == 'particles')
    assert particles['source'] == dict(document='DamBreakTank', objects=['WaterColumn'])
    current = [] if change == 'deleted' else [dict(document='SavedFileName', objects=['WaterColumn'])]
    assert particles['current_source_geometry'] == current
    if current:
        assert relation['action']['source_geometry'] == current
    else:
        assert relation['action']['type'] == 'details'
    assert all(p.read_bytes() == value for p, value in protected.items())


@pytest.mark.parametrize('problem', ['wrong-file', 'ambiguous-path', 'uid-replaced', 'bare-alias'])
def test_current_reference_never_matches_by_repeated_object_name_or_unverified_alias(scene, problem):
    root, document, _ = scene
    sources = engineering.geometry_sources(root, [dict(document='DamBreakTank', objects=['WaterColumn'])], document)
    current = document['documents'][0]
    current['name'] = 'RestoredName'
    document['restored_document_names'] = {'DamBreakTank': 'RestoredName'}
    if problem == 'wrong-file':
        current['path'] = 'models/unrelated.FCStd'
    elif problem == 'ambiguous-path':
        document['documents'].append(dict(current, name='DuplicateOpen'))
    elif problem == 'uid-replaced':
        sources[0]['document_uid'] = 'original-native-uid'
        current['uid'] = 'replacement-native-uid'
    else:
        sources[0].pop('path')
    assert engineering._current_source_references(root, sources, document) == []
    assert engineering._source_freshness(root, sources, document)[0] == 'unknown'


def test_optional_uid_and_verified_restore_proof_allow_pathless_historical_reference(scene):
    root, document, _ = scene
    current = document['documents'][0]
    current.update(name='RestoredName', uid='actual-native-uid')
    source = dict(document='DamBreakTank', objects=['WaterColumn'])
    proof = dict(document='RestoredName', path=current['path'], uid=current['uid'],
                 sha256=current['sha256'], verified=True)
    document['restored_document_sources'] = {'DamBreakTank': proof}
    expected = [dict(document='RestoredName', objects=['WaterColumn'])]
    assert engineering._current_source_references(root, source, document) == expected
    proof['verified'] = False
    assert engineering._current_source_references(root, source, document) == []
    proof['verified'] = True
    proof['path'] = 'models/wrong-file.FCStd'
    assert engineering._current_source_references(root, source, document) == []


def bind(root, analysis_id, validation='validation-one', job='job-one'):
    engineering.capture_validation(root, validation, envelope(), analysis_id)
    engineering.capture_submission(root, validation)
    engineering.bind_job(root, job, validation)
    state = engineering._read(root / '.solver-integration/state.json')
    state.setdefault('jobs', {})[job] = dict(validation_id=validation, title='溃坝真实计算', status='succeeded')
    write(root / '.solver-integration/state.json', state)
    write(root / 'results' / job / 'result-manifest.json', dict(job_id=job, datasets=[dict(id='water')]))


def node(tree, key):
    return next(item for item in tree['nodes'] if item['id'] == key)


def test_pure_stdlib_projection_revision_changes_only_with_semantic_content(scene):
    root, document, path = scene
    register(root)
    first = engineering.reconcile(root)
    document['revision'] = 32
    document['documents'][0].update(label='重命名', sha256='c' * 64)
    document['documents'][0]['features'][0].update(label='新名字', visible=False, color=[1, 0, 0])
    write(path, document)
    second = engineering.reconcile(root)
    assert second == first
    assert node(first, 'geometry')['parent'] == 'engineering-root'
    assert not any(item['kind'] == 'native_object' for item in first['nodes'])


@pytest.mark.parametrize('change', ['shape', 'placement', 'delete'])
def test_model_changes_invalidate_downstream_not_historical_numeric_status(scene, change):
    root, document, path = scene
    analysis = register(root)
    bind(root, analysis)
    first = engineering.reconcile(root)
    assert node(first, 'job:job-one')['freshness'] == 'current'
    feature = document['documents'][0]['features'][0]
    if change == 'shape':
        feature['shape_fingerprint'] = 'd' * 64
    elif change == 'placement':
        feature['placement']['base'][0] = 20
    else:
        document['documents'][0]['features'] = []
    write(path, document)
    tree = engineering.reconcile(root)
    assert node(tree, 'job:job-one')['status'] == 'succeeded'
    assert node(tree, 'job:job-one')['freshness'] == 'stale'
    assert node(tree, 'job:job-one:result')['status'] == 'stale'


def test_unknown_old_job_never_inherits_current_model(scene):
    root, _, _ = scene
    register(root)
    write(root / '.solver-integration/state.json', dict(jobs={'job-old': dict(title='历史任务', status='succeeded')}))
    tree = engineering.reconcile(root)
    assert node(tree, 'job:job-old')['freshness'] == 'unknown'
    assert node(tree, 'job:job-old')['parent'].startswith('analysis:unlinked-analysis:')
    assert 'engineering_association' not in node(tree, 'job:job-old'), 'Missing history is not an explicitly empty association'


def test_parameter_only_validation_does_not_bind_nearby_cad(scene):
    root, _, _ = scene
    register(root)
    bind(root, None)
    snapshot = engineering._read(root / '.particraft/engineering/jobs/job-one.json')['snapshot']
    assert snapshot['geometry'] == [] and snapshot['analysis_id'] is None
    protected = {path: path.read_bytes() for folder in ('jobs', 'validations', 'submissions')
                 for path in (root / '.particraft/engineering' / folder).glob('*.json')}
    tree = engineering.reconcile(root)
    assert node(tree, 'job:job-one')['freshness'] == 'unknown'
    assert node(tree, 'job:job-one')['status'] == 'succeeded'
    assert node(tree, 'job:job-one')['engineering_association'] == 'unrecorded'
    assert node(tree, 'job:job-one:result')['engineering_association'] == 'unrecorded'
    assert all(path.read_bytes() == original for path, original in protected.items())


@pytest.mark.parametrize('change', ['missing-analysis-key', 'declared-analysis', 'geometry', 'discretization', 'missing-geometry'])
def test_only_explicitly_empty_job_associations_receive_precise_notice(scene, change):
    root, _, _ = scene
    bind(root, None)
    path = root / '.particraft/engineering/jobs/job-one.json'
    value = engineering._read(path)
    snapshot = value['snapshot']
    if change == 'missing-analysis-key':
        snapshot.pop('analysis_id')
    elif change == 'declared-analysis':
        snapshot['analysis_id'] = register(root)
    elif change == 'geometry':
        snapshot['geometry'] = [dict(document='ClosedDocument', objects=['Original'])]
    elif change == 'discretization':
        snapshot['discretizations'] = [dict(manifest_path=str(root/'absent-manifest.json'), sha256='a'*64)]
    else:
        snapshot.pop('geometry')
    write(path, value)
    tree = engineering.reconcile(root)
    assert 'engineering_association' not in node(tree, 'job:job-one')
    assert 'engineering_association' not in node(tree, 'job:job-one:result')


def test_submission_retry_keeps_frozen_source_and_does_not_relabel_old_geometry(scene):
    root, document, path = scene
    analysis = register(root)
    engineering.capture_validation(root, 'validation-one', envelope(), analysis)
    first = engineering.capture_submission(root, 'validation-one')
    document['documents'][0]['features'][0]['shape_fingerprint'] = 'd' * 64
    write(path, document)
    assert engineering.capture_submission(root, 'validation-one') == first
    # A new real validation receives the new source identity.
    next_value = engineering.capture_validation(root, 'validation-two', envelope(), analysis)
    assert next_value['geometry'][0]['signature'] != first['geometry'][0]['signature']


def test_settings_change_stale_and_new_calculation_folds_history(scene):
    root, _, _ = scene
    analysis = register(root)
    bind(root, analysis)
    changed = envelope()['document']['parameters']
    changed['solver']['time'] = 2
    engineering.register_analysis(root, dict(analysis_id=analysis, label='纯水体溃坝', parameters=changed))
    assert node(engineering.reconcile(root), 'job:job-one')['freshness'] == 'stale'
    bind(root, analysis, 'validation-two', 'job-two')
    tree = engineering.reconcile(root)
    assert node(tree, 'job:job-one')['parent'].endswith(':history')
    assert node(tree, 'job:job-two')['parent'].endswith(':calculations')


def test_reference_validation_and_result_file_registration_are_real(scene):
    root, _, _ = scene
    with pytest.raises(ValueError, match='不存在'):
        engineering.register_analysis(root, dict(label='工况', source_geometry=[dict(document='DamBreakTank', objects=['Missing'])]))
    with pytest.raises(ValueError, match='尚不存在'):
        engineering.register_artifact(root, dict(path='missing.xlsx', label='压力表'))
    bind(root, register(root))
    target = root / 'reports' / '压力数据.csv'
    target.parent.mkdir()
    target.write_text('时间,压力\n0,10\n', encoding='utf-8')
    result = engineering.register_artifact(root, dict(path=str(target), label='压力数据', category='表格', job_id='job-one'))
    assert result['artifact']['sha256'] == hashlib.sha256(target.read_bytes()).hexdigest()
    artifact = next(item for item in result['engineering']['nodes'] if item['kind'] == 'artifact')
    assert artifact['parent'] == 'job:job-one'
    target.write_text('时间,压力\n0,20\n', encoding='utf-8')
    assert node(engineering.reconcile(root), artifact['id'])['status'] == 'stale'
    with pytest.raises(ValueError, match='未登记'):
        engineering.register_artifact(root, dict(path=str(target), label='其他', job_id='foreign-job'))


def test_geometry_unknown_when_document_closed_instead_of_guessing_deleted(scene):
    root, _, path = scene
    bind(root, register(root))
    write(path, dict(documents=[]))
    assert node(engineering.reconcile(root), 'job:job-one')['freshness'] == 'unknown'


def test_discretization_requires_full_files_and_tracks_actual_source(scene):
    root, document, path = scene
    folder = root / 'discretization' / 'real-receipt'
    folder.mkdir(parents=True)
    manifest = dict(schema_version='particraft-discretization/v1', units='m',
                    source=dict(document='DamBreakTank', objects=['WaterColumn'], shape_fingerprints={'WaterColumn': 'a' * 64}),
                    grid=dict(axes={axis: axis + '.npy' for axis in 'xyz'}, cell_count=4256), particles=None)
    write(folder / 'manifest.json', manifest)
    with pytest.raises(ValueError, match='数据缺失'):
        engineering.register_analysis(root, dict(label='离散分析', discretization_manifests=[str(folder / 'manifest.json')]))
    for axis in 'xyz':
        (folder / (axis + '.npy')).write_bytes(b'authoritative-axis-file-receipt')
    first = engineering.reconcile(root)
    grid = next(item for item in first['nodes'] if item['kind'] == 'grid')
    assert grid['status'] == 'current'
    document['documents'][0]['features'][0]['shape_fingerprint'] = 'e' * 64
    write(path, document)
    assert node(engineering.reconcile(root), grid['id'])['status'] == 'stale'


def test_no_raw_version_identifiers_in_labels_and_every_parent_exists(scene):
    root, _, _ = scene
    bind(root, register(root))
    tree = engineering.reconcile(root)
    ids = {item['id'] for item in tree['nodes']}
    assert len(ids) == len(tree['nodes'])
    assert all(item['parent'] is None or item['parent'] in ids for item in tree['nodes'])
    assert not any('job-one' in item['label'] or 'validation-one' in item['label'] for item in tree['nodes'])


def test_complete_native_parameters_are_kept_without_feature_whitelist(scene):
    root, _, _ = scene
    parameters = dict(future_native_physics=dict(arbitrary=[1, 2, 3]))
    analysis = engineering.register_analysis(root, dict(label='完整工况', parameters=parameters))['analysis_id']
    saved = engineering._read(root / '.particraft/engineering/analyses' / (analysis + '.json'))
    assert saved['parameters'] == parameters


def test_authoritative_background_job_overlay_rejects_foreign_and_older_receipts(scene):
    root, _, _ = scene
    bind(root, register(root))
    state_file = root / '.solver-integration/state.json'
    state = engineering._read(state_file)
    state['jobs']['job-one'].update(status='running', status_checked_at=100)
    write(state_file, state)
    original = state_file.read_bytes()
    receipt_file = root / '.particraft/engineering/job-status/job-one.json'
    solver = envelope()['solver']
    receipt = dict(job_id='job-one', status='succeeded', job=dict(job_id='job-one', status='succeeded'),
                   checked_at=101, solver=solver)
    write(receipt_file, receipt)
    assert node(engineering.reconcile(root), 'job:job-one')['status'] == 'succeeded'
    assert state_file.read_bytes() == original
    for invalid in (dict(receipt, job_id='foreign'), dict(receipt, checked_at=99),
                    dict(receipt, solver=dict(id='wrong')), dict(receipt, job=dict(job_id='foreign', status='succeeded'))):
        write(receipt_file, invalid)
        assert node(engineering.reconcile(root), 'job:job-one')['status'] == 'running'


@pytest.mark.parametrize('receipt_change,accepted', [
    ({}, True), ({'descriptor_revision': 'd' * 64}, True),
    ({'descriptor_revision': 'e' * 64}, False), ({'build': 'wrong-build'}, False),
    ({'build': None}, False), ({'id': 'wrong-solver'}, False), ({'version': '1.0.0'}, False),
])
def test_real_envelope_descriptor_revision_does_not_hide_valid_background_status(scene, receipt_change, accepted):
    root, _, _ = scene
    identity = dict(id='mpm.partitioned.solid-water', version='2.0.0', build='f' * 64)
    complete_input = envelope()
    complete_input['solver'] = dict(identity, descriptor_revision='d' * 64)
    analysis = register(root)
    engineering.capture_validation(root, 'validation-real-identity', complete_input, analysis)
    engineering.bind_job(root, 'job-real-identity', 'validation-real-identity')
    write(root / '.solver-integration/state.json', dict(solver=identity, descriptor_revision='d' * 64,
        jobs={'job-real-identity': dict(title='真实交付版本计算', status='running', status_checked_at=10)}))
    receipt_solver = dict(identity, **receipt_change)
    write(root / '.particraft/engineering/job-status/job-real-identity.json', dict(job_id='job-real-identity',
        status='succeeded', job=dict(job_id='job-real-identity', status='succeeded'), solver=receipt_solver, checked_at=11))
    tree = engineering.reconcile(root)
    assert node(tree, 'job:job-real-identity')['status'] == ('succeeded' if accepted else 'running')


def test_saved_geometry_archive_is_immutable_and_unsaved_geometry_is_explicit(scene):
    root, document, path = scene
    native = root / 'models/水槽.FCStd'
    native.parent.mkdir()
    native.write_bytes(b'real-native-file-receipt')
    doc = document['documents'][0]
    doc.update(saved_current=True, sha256=hashlib.sha256(native.read_bytes()).hexdigest())
    write(path, document)
    analysis = register(root)
    value = engineering.capture_validation(root, 'validation-saved', envelope(), analysis)
    source = value['geometry'][0]
    assert source['snapshot_geometry_available']
    frozen = Path(source['frozen_document_path'])
    assert frozen.read_bytes() == native.read_bytes()
    native.write_bytes(b'later-user-model-file')
    assert frozen.read_bytes() == b'real-native-file-receipt'
    doc.update(saved_current=False, sha256=hashlib.sha256(native.read_bytes()).hexdigest())
    write(path, document)
    next_value = engineering.capture_validation(root, 'validation-unsaved', envelope(), analysis)
    assert not next_value['geometry'][0]['snapshot_geometry_available']
    assert '仅保留' in next_value['geometry'][0]['snapshot_geometry_unavailable']


def test_empty_analysis_has_no_placeholder_folders(scene):
    root, _, _ = scene
    analysis = register(root)
    tree = engineering.reconcile(root)
    assert not any(item['parent'] == 'analysis:' + analysis for item in tree['nodes'])
    engineering.register_analysis(root, dict(analysis_id=analysis, label='水体计算', parameters={'water': {'enabled': True}}))
    tree = engineering.reconcile(root)
    children = [item['kind'] for item in tree['nodes'] if item['parent'] == 'analysis:' + analysis]
    assert children == ['physics']


def test_explicit_multi_body_relation_is_verified_and_never_guessed_from_contact_parameters(scene):
    root, document, path = scene
    base = copy.deepcopy(document['documents'][0]['features'][0])
    base.update(name='BasePlate', label='底板', shape_fingerprint='f' * 64)
    document['documents'][0]['features'].append(base)
    write(path, document)
    analysis = register(root)
    engineering.register_analysis(root, dict(analysis_id=analysis, label='实际接触', parameters={'contact': {'enabled': True}}))
    assert not any(item['kind'] == 'relation' for item in engineering.reconcile(root)['nodes'])
    engineering.register_analysis(root, dict(analysis_id=analysis, label='实际接触', relations=[
        dict(label='水体与底板的耦合', kind='future_native_relation', source_geometry=[
            dict(document='DamBreakTank', objects=['WaterColumn', 'BasePlate'])], parameter_path='contact.future')]))
    relation = next(item for item in engineering.reconcile(root)['nodes'] if item['kind'] == 'relation')
    assert relation['action']['objects'] == ['BasePlate', 'WaterColumn']
    assert relation['status'] == 'current'
    with pytest.raises(ValueError, match='不存在'):
        engineering.register_analysis(root, dict(analysis_id=analysis, label='无效', relations=[
            dict(label='错误关系', kind='contact', source_geometry=[dict(document='DamBreakTank', objects=['Missing'])])]))


@pytest.mark.parametrize('modified', [None, 'background', 'target'])
def test_particle_freshness_tracks_background_and_target_independently(scene, modified):
    root, document, path = scene
    background = copy.deepcopy(document['documents'][0]['features'][0])
    background.update(name='DomainBox', shape_fingerprint='d' * 64)
    document['documents'][0]['features'].append(background)
    write(path, document)
    folder = root / 'discretization/actual-target-receipt'
    folder.mkdir(parents=True)
    for name in ('x.npy', 'y.npy', 'z.npy', 'positions.npy'):
        (folder / name).write_bytes(b'immutable-complete-array-file-receipt')
    manifest = dict(schema_version='particraft-discretization/v1', units='m',
                    source=dict(document='DamBreakTank', objects=['WaterColumn'],
                                shape_fingerprints={'WaterColumn': 'a' * 64},
                                grid_source=dict(geometry_source=dict(document='DamBreakTank', objects=['DomainBox'],
                                    shape_fingerprints={'DomainBox': 'd' * 64}))),
                    grid=dict(axes={axis: axis + '.npy' for axis in 'xyz'}, cell_count=4256),
                    particles=dict(positions='positions.npy', count=2560))
    write(folder / 'manifest.json', manifest)
    if modified == 'background':
        background['shape_fingerprint'] = 'e' * 64
    elif modified == 'target':
        document['documents'][0]['features'][0]['shape_fingerprint'] = 'f' * 64
    write(path, document)
    result = engineering._discrete(root, folder / 'manifest.json')
    assert result['freshness'] == ('stale' if modified else 'current')
    assert result['grid_geometry_source']['objects'] == ['DomainBox']
    if modified == 'background':
        assert '背景网格' in result['reasons'][0]


def standalone_manifest(root, name, *, particles=False, objects=None, background=None):
    folder = root / 'discretization' / name
    folder.mkdir(parents=True)
    for axis in 'xyz':
        (folder / (axis + '.npy')).write_bytes(b'complete-authoritative-array')
    source = dict(document='DamBreakTank', objects=objects or ['WaterColumn'],
                  shape_fingerprints={obj: 'a' * 64 for obj in objects or ['WaterColumn']})
    if background:
        source['grid_source'] = dict(path=str(background), manifest_sha256=engineering._file_hash(background))
    manifest = dict(schema_version='particraft-discretization/v1', units='m', source=source,
                    grid=dict(axes={axis: axis + '.npy' for axis in 'xyz'}, cell_count=4256), particles=None)
    if particles:
        (folder / 'positions.npy').write_bytes(b'complete-authoritative-particle-array')
        manifest['particles'] = dict(positions='positions.npy', count=2560)
    write(folder / 'manifest.json', manifest)
    return folder / 'manifest.json'


def completed_discrete_receipt(root, manifest, task_id, timestamp=None):
    write(root / '.particraft/discretization/tasks' / (task_id + '.json'), dict(
        task_id=task_id, output_directory=str(manifest.parent), title='真实离散成果'))
    task = dict(task_id=task_id, status='completed', working_directory=str(root))
    if timestamp is not None:
        task['created_at'] = timestamp - 1
        task['completed_at'] = timestamp
    write(root / '.particraft/python/tasks' / task_id / 'task.json', task)


def test_frozen_job_and_transitive_background_sources_do_not_reappear_as_independent(scene):
    root, _, _ = scene
    background = standalone_manifest(root, 'background')
    old_particles = standalone_manifest(root, 'old-particles', particles=True, background=background)
    current_particles = standalone_manifest(root, 'current-particles', particles=True, background=background)
    analysis = engineering.register_analysis(root, dict(label='当前分析', discretization_manifests=[str(current_particles)]))['analysis_id']
    write(root / '.solver-integration/state.json', dict(jobs={'job-frozen': dict(title='原计算', status='succeeded')}))
    write(root / '.particraft/engineering/jobs/job-frozen.json', dict(job_id='job-frozen', snapshot=dict(
        analysis_id=analysis, discretizations=[engineering._discrete(root, old_particles)])))
    before = {path: path.read_bytes() for path in (background, old_particles, current_particles)}
    tree = engineering.reconcile(root)
    assert not any(item['id'] == 'analysis:unassigned-discretization' for item in tree['nodes'])
    history = node(tree, 'analysis:' + analysis + ':discretization:history')
    assert history['collapsed']
    assert any(item.get('action', {}).get('manifest_path') == str(old_particles) and item['parent'] == history['id']
               for item in tree['nodes'])
    assert all(path.read_bytes() == body for path, body in before.items())


def test_independent_completed_and_untimed_files_remain_collapsed_without_a_new_analysis(scene):
    root, _, _ = scene
    old = standalone_manifest(root, 'old', particles=True)
    current = standalone_manifest(root, 'current', particles=True)
    unknown = standalone_manifest(root, 'unknown', particles=True)
    grid = standalone_manifest(root, 'grid')
    other = standalone_manifest(root, 'other-body', particles=True, objects=['OtherBody'])
    completed_discrete_receipt(root, old, 'python-' + '1' * 32, 100)
    completed_discrete_receipt(root, current, 'python-' + '2' * 32, 200)
    completed_discrete_receipt(root, unknown, 'python-' + '3' * 32)
    completed_discrete_receipt(root, grid, 'python-' + '4' * 32, 50)
    completed_discrete_receipt(root, other, 'python-' + '5' * 32, 80)
    tree = engineering.reconcile(root)
    history = next(item for item in tree['nodes'] if item.get('label') == '未归档成果')
    assert history['collapsed'] is True
    assert not any(item['id'] == 'analysis:unassigned-discretization' for item in tree['nodes'])
    discrete = {item['action']['manifest_path']: item for item in tree['nodes']
                if item.get('kind') in {'grid', 'particles'}}
    assert discrete[str(old)]['parent'] == history['id']
    assert discrete[str(unknown)]['parent'] == history['id']
    for manifest in (current, grid, other):
        assert discrete[str(manifest)]['parent'] == history['id']
    assert all(manifest.is_file() for manifest in (old, current, unknown, grid, other))


def test_unregistered_binding_does_not_hide_independent_files_and_equal_times_do_not_invent_order(scene):
    root, _, _ = scene
    first = standalone_manifest(root, 'first')
    second = standalone_manifest(root, 'second')
    write(root / '.particraft/engineering/jobs/job-unregistered.json', dict(job_id='job-unregistered', snapshot=dict(
        discretizations=[engineering._discrete(root, first)])))
    completed_discrete_receipt(root, first, 'python-' + '6' * 32, 100)
    completed_discrete_receipt(root, second, 'python-' + '7' * 32, 100)
    tree = engineering.reconcile(root)
    history = next(item for item in tree['nodes'] if item.get('label') == '未归档成果')
    assert len([item for item in tree['nodes'] if item['parent'] == history['id']]) == 2


def test_native_document_branches_keep_repeated_labels_and_discretizations_separate(scene):
    root, document, receipt = scene
    first = document['documents'][0]
    first.update(label='同名方案', uid='first-native-document')
    second = copy.deepcopy(first)
    second.update(name='OtherNativeDocument', path='models/另一个模型.FCStd', uid='second-native-document')
    document['documents'].append(second)
    write(receipt, document)
    first_mesh = standalone_manifest(root, 'first-grid')
    second_mesh = standalone_manifest(root, 'second-particles', particles=True)
    unresolved = standalone_manifest(root, 'foreign-same-object')
    for path, source_document in [(first_mesh, first), (second_mesh, second)]:
        value = engineering._read(path)
        value['source'].update(document=source_document['name'], path=source_document['path'],
                               document_uid=source_document['uid'])
        write(path, value)
    invalid = engineering._read(unresolved)
    invalid['source']['path'] = 'models/unrelated.FCStd'
    write(unresolved, invalid)
    protected = {path: path.read_bytes() for path in (receipt, first_mesh, second_mesh, unresolved)}

    tree = engineering.reconcile(root)
    branches = {item['source']['document']: item for item in tree['nodes'] if item['kind'] == 'geometry_document'}
    assert len(branches) == 2 and len({item['id'] for item in branches.values()}) == 2
    assert {item['label'] for item in branches.values()} == {'同名方案'}
    assert all(item['parent'] == 'geometry' for item in branches.values())
    assert all(item['collapsed'] is True for item in branches.values())
    discrete = {item['action']['manifest_path']: item for item in tree['nodes'] if item['kind'] in ('grid', 'particles')}
    assert discrete[str(first_mesh)]['parent'] == branches[first['name']]['id']
    assert discrete[str(second_mesh)]['parent'] == branches[second['name']]['id']
    assert discrete[str(first_mesh)]['calculation_association'] == 'unbound'
    assert discrete[str(unresolved)]['parent'] == 'unfiled-artifacts'
    assert all(path.read_bytes() == value for path, value in protected.items())
    original_ids = {item['source']['document_uid']: item['id'] for item in branches.values()}
    document['documents'].reverse()
    second.update(name='RestoredNativeName', label='修改后的方案标题')
    after = engineering.reconcile(root, document)
    assert {item['source']['document_uid']: item['id'] for item in after['nodes']
            if item['kind'] == 'geometry_document'} == original_ids


def test_twice_opened_native_file_keeps_two_document_scopes(tmp_path):
    original = dict(name='Original', label='同一文件', path='models/same.FCStd', uid='same-native-file-uid')
    duplicate = dict(original, name='SecondOpen')
    nodes = engineering._geometry_document_nodes(tmp_path, dict(documents=[original, duplicate]))
    assert len(nodes) == 2 and nodes[0]['id'] != nodes[1]['id']
    assert {item['source']['document'] for item in nodes} == {'Original', 'SecondOpen'}


def test_artifact_file_integrity_and_model_freshness_are_independent(scene):
    root, document, path = scene
    bind(root, register(root))
    target = root / 'reports/真实压力.csv'
    target.parent.mkdir()
    target.write_text('time,pressure\n0,10\n', encoding='utf-8')
    engineering.register_artifact(root, dict(path=str(target), label='压力数据', job_id='job-one', category='表格'))
    document['documents'][0]['features'][0]['shape_fingerprint'] = 'c' * 64
    write(path, document)
    artifact = next(item for item in engineering.reconcile(root)['nodes'] if item['kind'] == 'artifact')
    assert artifact['job_id'] == 'job-one'
    assert artifact['status'] == 'current'
    assert artifact['freshness'] == 'stale'
    assert '修改' in artifact['detail']
    unbound = engineering.register_artifact(root, dict(path=str(target), label='未关联副本'))
    assert not any(item['id'] == 'artifact:' + unbound['artifact_id'] for item in unbound['engineering']['nodes'])
    assert (root / '.particraft/engineering/artifacts' / (unbound['artifact_id'] + '.json')).is_file()


def test_same_stage_replaces_current_slot_and_real_coordinate_or_mass_changes_create_history(scene):
    root, _, _ = scene
    first = standalone_manifest(root, 'first-particles', particles=True)
    second = standalone_manifest(root, 'second-particles', particles=True)
    for manifest in (first, second):
        value = json.loads(manifest.read_text('utf-8'))
        value['particles'].update(count=2, masses='masses.npy')
        write(manifest, value)
        np.save(manifest.parent / 'positions.npy', [[.0025, .0025, .0025], [.0075, .0025, .0025]])
        np.save(manifest.parent / 'masses.npy', [1., 1.])
    analysis = register(root)
    engineering.register_analysis(root, dict(analysis_id=analysis, label='水体分析', discretization_manifests=[str(first)]))
    bind(root, analysis)
    frozen_path = root / '.particraft/engineering/jobs/job-one.json'
    frozen_bytes = frozen_path.read_bytes()
    first_node = next(item for item in engineering.reconcile(root)['nodes'] if item['kind'] == 'particles')
    # Same count and metadata, different actual full particle coordinates.
    np.save(second.parent / 'positions.npy', [[.003, .0025, .0025], [.0075, .0025, .0025]])
    response = engineering.register_analysis(root, dict(analysis_id=analysis, label='水体分析', discretization_manifests=[str(second)]))
    saved = response['analysis']
    assert len(saved['discretizations']) == len(saved['discretization_history']) == 1
    assert saved['discretizations'][0]['data_signature'] != saved['discretization_history'][0]['data_signature']
    current = node(response['engineering'], first_node['id'])
    assert current['action']['manifest_path'] == str(second)
    history = node(response['engineering'], 'analysis:' + analysis + ':discretization:history')
    assert history['collapsed']
    assert node(response['engineering'], 'job:job-one')['freshness'] == 'stale'
    assert frozen_path.read_bytes() == frozen_bytes
    # Changing mass alone with identical positions/count must also be a real
    # data change; a counts/density-only equivalence shortcut is not allowed.
    previous_signature = saved['discretizations'][0]['data_signature']
    np.save(second.parent / 'masses.npy', [1., 2.])
    response = engineering.register_analysis(root, dict(analysis_id=analysis, label='水体分析', discretization_manifests=[str(second)]))
    assert response['analysis']['discretizations'][0]['data_signature'] != previous_signature
    assert len(response['analysis']['discretization_history']) == 2
    older_changed = next(item for item in response['engineering']['nodes']
                         if item['kind'] == 'particles' and item['parent'] == history['id']
                         and item.get('action', {}).get('manifest_path') == str(second))
    assert older_changed['action']['type'] == 'details'


def test_repeating_same_real_data_updates_reference_without_new_stage_version_or_job_staleness(scene):
    root, _, _ = scene
    first = standalone_manifest(root, 'repeat-first', particles=True)
    second = standalone_manifest(root, 'repeat-second', particles=True)
    analysis = register(root)
    engineering.register_analysis(root, dict(analysis_id=analysis, label='水体分析', discretization_manifests=[str(first)]))
    bind(root, analysis)
    prior = engineering.reconcile(root)
    current_id = next(item['id'] for item in prior['nodes'] if item['kind'] == 'particles')
    response = engineering.register_analysis(root, dict(analysis_id=analysis, label='水体分析', discretization_manifests=[str(second)]))
    assert response['analysis']['discretization_history'] == []
    assert node(response['engineering'], current_id)['action']['manifest_path'] == str(second)
    assert node(response['engineering'], 'job:job-one')['freshness'] == 'current'
    assert first.is_file() and second.is_file()


def test_settings_are_stage_details_and_only_semantic_changes_get_stage_history(scene):
    root, _, _ = scene
    analysis = register(root)
    parameters = dict(grid=dict(spacing=.01), water=dict(enabled=True), solver=dict(dt=.001),
                      output=dict(stride=10), future_native_field=dict(unrestricted=True))
    args = dict(analysis_id=analysis, label='实际工况', parameters=parameters)
    engineering.register_analysis(root, args)
    unchanged = engineering.register_analysis(root, args)
    assert unchanged['analysis']['stage_history'] == []
    assert not any(item.get('kind') == 'setting' or ':parameter:' in item['id'] for item in unchanged['engineering']['nodes'])
    assert unchanged['analysis']['parameters'] == parameters
    changed = copy.deepcopy(parameters)
    changed['water']['enabled'] = False
    response = engineering.register_analysis(root, dict(args, parameters=changed))
    assert len(response['analysis']['stage_history']) == 1
    assert response['analysis']['stage_history'][0]['stage'] == 'physics'
    history = node(response['engineering'], 'analysis:' + analysis + ':physics:history')
    assert history['collapsed'] is True
    assert not any(item['id'] == 'analysis:' + analysis + ':solver_settings:history' for item in response['engineering']['nodes'])


def test_same_file_content_hides_unbound_duplicate_but_preserves_true_multiple_job_links(scene):
    root, _, _ = scene
    analysis = register(root)
    bind(root, analysis)
    bind(root, analysis, 'validation-two', 'job-two')
    file = root / 'reports/shared-curve.svg'
    file.parent.mkdir()
    file.write_text('<svg/>', encoding='utf-8')
    unbound = engineering.register_artifact(root, dict(path=str(file), label='曲线'))
    engineering.register_artifact(root, dict(path=str(file), label='第一项计算曲线', job_id='job-one'))
    response = engineering.register_artifact(root, dict(path=str(file), label='第二项计算曲线', job_id='job-two'))
    files = [item for item in response['engineering']['nodes'] if item['kind'] == 'artifact']
    assert len(files) == 2 and {item['job_id'] for item in files} == {'job-one', 'job-two'}
    assert (root / '.particraft/engineering/artifacts' / (unbound['artifact_id'] + '.json')).is_file()
    assert len(list((root / '.particraft/engineering/artifacts').glob('*.json'))) == 3


def test_engineering_tool_discovers_real_paths_and_returns_full_unrestricted_analysis(scene):
    root, _, _ = scene
    parameters = dict(solver=dict(dt=.001, future_native_solver_option={'all_fields': [1, 2, 3]}),
                      unknown_physics=dict(custom_contact_kind='retained', nested={'arbitrary': True}))
    analysis = engineering.register_analysis(root, dict(label='完整真实工况', parameters=parameters,
        source_geometry=[dict(document='DamBreakTank', objects=['WaterColumn'])],
        relations=[dict(label='真实对象关联', kind='future_native_relation',
                        source_geometry=[dict(document='DamBreakTank', objects=['WaterColumn'])],
                        additional_native_metadata={'retained': ['all', 'values']})]))['analysis_id']
    index = engineering.invoke(root, 'get_engineering_state', {})
    assert len(index['analysis_records']) == 1
    item = index['analysis_records'][0]
    assert item['analysis_id'] == analysis and item['label'] == '完整真实工况'
    assert Path(item['path']).is_file()
    assert Path(item['path']).resolve() == (root / '.particraft/engineering/analyses' / (analysis + '.json')).resolve()
    assert 'parameters' not in item
    assert set(item['stage_revisions']) == {'geometry', 'discretization', 'physics', 'solver_settings'}
    full = engineering.invoke(root, 'get_engineering_state', dict(analysis_id=analysis))
    actual = json.loads(Path(full['analysis_path']).read_text('utf-8'))
    assert full['analysis'] == actual
    assert full['analysis']['parameters'] == parameters
    assert full['analysis']['relations'][0]['additional_native_metadata'] == {'retained': ['all', 'values']}
    assert 'discretizations' in full['analysis'] and 'stage_history' in full['analysis']


def test_unknown_analysis_reference_never_falls_back_to_latest_or_other_analysis(scene):
    root, _, _ = scene
    register(root)
    with pytest.raises(ValueError, match='未返回其他分析'):
        engineering.invoke(root, 'get_engineering_state', dict(analysis_id='analysis-missing'))
    with pytest.raises(ValueError, match='格式无效'):
        engineering.invoke(root, 'get_engineering_state', dict(analysis_id='../analyses/other'))


def test_stage_identity_ignores_display_and_save_metadata_but_preserves_frozen_record(scene):
    root, document, path = scene
    analysis = register(root)
    relation = dict(label='对象间的实际关系', kind='native_relation', coefficient=.2,
                    source_geometry=[dict(document='DamBreakTank', objects=['WaterColumn'])])
    engineering.register_analysis(root, dict(analysis_id=analysis, label='真实分析', relations=[relation],
        parameters={'water': {'enabled': True}}))
    bind(root, analysis)
    before = engineering.invoke(root, 'get_engineering_state', {})['analysis_records'][0]['stage_revisions']
    before_history = json.loads((root / '.particraft/engineering/analyses' / (analysis + '.json')).read_text('utf-8'))['stage_history']
    frozen_path = root / '.particraft/engineering/jobs/job-one.json'
    frozen = frozen_path.read_bytes()
    doc = document['documents'][0]
    doc.update(sha256='f' * 64, saved_current=True, label='显示名称已修改')
    doc['features'][0].update(label='新的显示名称', visible=False, color=[.1, .2, .3])
    write(path, document)
    relation['label'] = '仅调整关系的显示名称'
    response = engineering.register_analysis(root, dict(analysis_id=analysis, label='重命名分析',
        source_geometry=[dict(document='DamBreakTank', objects=['WaterColumn'])], relations=[relation]))
    after = engineering.invoke(root, 'get_engineering_state', {})['analysis_records'][0]['stage_revisions']
    assert after['geometry'] == before['geometry']
    assert after['physics'] == before['physics']
    assert response['analysis']['stage_history'] == before_history
    assert node(response['engineering'], 'job:job-one')['freshness'] == 'current'
    assert frozen_path.read_bytes() == frozen


def test_real_geometry_placement_and_relation_fields_still_change_semantic_stage(scene):
    root, document, path = scene
    analysis = register(root)
    relation = dict(label='实际关系', kind='native_relation', coefficient=.2,
                    source_geometry=[dict(document='DamBreakTank', objects=['WaterColumn'])])
    engineering.register_analysis(root, dict(analysis_id=analysis, label='真实分析', relations=[relation]))
    before = engineering.invoke(root, 'get_engineering_state', {})['analysis_records'][0]['stage_revisions']
    document['documents'][0]['features'][0]['placement']['base'][0] = 1
    write(path, document)
    engineering.register_analysis(root, dict(analysis_id=analysis, label='真实分析',
        source_geometry=[dict(document='DamBreakTank', objects=['WaterColumn'])], relations=[relation]))
    moved = engineering.invoke(root, 'get_engineering_state', {})['analysis_records'][0]['stage_revisions']
    assert moved['geometry'] != before['geometry']
    relation['coefficient'] = .3
    changed = engineering.register_analysis(root, dict(analysis_id=analysis, label='真实分析', relations=[relation]))
    after = engineering.invoke(root, 'get_engineering_state', {})['analysis_records'][0]['stage_revisions']
    assert after['physics'] != moved['physics']
    assert changed['analysis']['relations'][0]['coefficient'] == .3


def test_submission_keys_reuse_only_their_validation_frozen_source(scene):
    from tianix_solver_mcp import integration_tools as tools
    root, document, path = scene
    analysis = register(root)
    first = engineering.capture_validation(root, 'validation-first', envelope(), analysis)
    state = dict(validation_id='validation-first', solver=dict(id='mpm.partitioned.solid-water'),
        validations={'validation-first': dict(analysis_id=analysis)})
    tools._save(root, state)

    class Client:
        workspace_id = 'owned-workspace'

        def submit(self, validation_id, key, title=None):
            return dict(job_id='job-' + validation_id + '-' + key, status='queued')

    client = Client()
    job_a = tools._submit(root, client, state, dict(validation_id='validation-first', idempotency_key='a', title='Original'), None)
    frozen = (root / '.particraft/engineering/submissions/validation-first.json').read_bytes()
    document['documents'][0]['features'][0]['shape_fingerprint'] = 'd' * 64
    write(path, document)
    second = engineering.capture_validation(root, 'validation-second', envelope(), analysis)
    assert second['geometry'][0]['signature'] != first['geometry'][0]['signature']
    state['validations']['validation-second'] = dict(analysis_id=analysis)
    tools._save(root, state)
    job_b = tools._submit(root, client, state, dict(validation_id='validation-second', idempotency_key='a', title='Changed source'), None)
    job_c = tools._submit(root, client, state, dict(validation_id='validation-first', idempotency_key='b', title='Rerun original frozen source'), None)
    assert (root / '.particraft/engineering/submissions/validation-first.json').read_bytes() == frozen
    read_job = lambda job: engineering._read(root / '.particraft/engineering/jobs' / (job['job_id'] + '.json'))['snapshot']
    assert read_job(job_a) == read_job(job_c)
    assert read_job(job_b)['geometry'][0]['signature'] == second['geometry'][0]['signature']
    assert read_job(job_c)['geometry'][0]['signature'] == first['geometry'][0]['signature']
    assert set(tools._load(root)['submissions']) == {'validation-first','validation-second'}
