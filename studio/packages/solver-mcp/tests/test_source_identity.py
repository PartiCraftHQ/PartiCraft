"""Pure receipt validation fixtures; real native Shape I/O is tested separately."""
from copy import deepcopy
import json
from pathlib import Path
import zipfile

import pytest

from tianix_solver_mcp import source_identity as identity


@pytest.fixture
def receipt(tmp_path):
    snapshot = tmp_path / 'immutable.brep'
    snapshot.write_bytes(b'immutable native file fixture; no geometry claim')
    pose = dict(base=[0., 0., 0.], rotation=[0., 0., 0., 1.])
    live = {n: dict(shape_fingerprint='live-' + n, placement=deepcopy(pose)) for n in ('First', 'Second')}
    frozen = {n: dict(shape_fingerprint='frozen-' + n, placement=deepcopy(pose)) for n in live}
    source = dict(document='Original', path=str(tmp_path / 'user.brep'), snapshot_path=str(snapshot),
                  sha256=identity.sha(snapshot), objects=sorted(live), placement_basis='global',
                  geometry_identities=live, geometry_signature=identity.digest(live),
                  frozen_geometry_identities=frozen, fingerprint_method=identity.METHOD,
                  shape_fingerprints={n: v['shape_fingerprint'] for n, v in frozen.items()})
    source['native_snapshot_binding'] = dict(schema='particraft-native-snapshot-binding/v1',
        saved_current=True, verified_frozen_identity=True, document=source['document'], path=source['path'],
        document_sha256=source['sha256'], objects=source['objects'], placement_basis='global',
        geometry_identities=live, geometry_signature=source['geometry_signature'])
    path = identity.proof_path(source)
    path.parent.mkdir(parents=True)
    output = path.parent / 'controlled.brep'
    with zipfile.ZipFile(output, 'w') as archive:
        archive.writestr('Document.xml', '<Document><Objects><Object name="Copy0" type="Part::Feature" />'
            '<Object name="Copy1" type="Part::Feature" /></Objects></Document>')
    proof = dict(identity.descriptor(source), runtime=dict(kernel_version=['fixture'], occ_version='fixture'),
                 output_path=str(output), output_sha256=identity.sha(output),
                 object_mapping=dict(First='Copy0', Second='Copy1'),
                 output_identities={n: dict(shape_fingerprint='normalized-' + n, placement=deepcopy(pose)) for n in live})
    path.write_text(json.dumps(proof), encoding='utf-8')
    return source, path, proof, output, snapshot


def test_complete_bound_group_is_read_without_writing_sources_or_proof(receipt):
    source, path, proof, output, snapshot = receipt
    protected = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in (path, output, snapshot)}
    assert identity.groups(source) == [proof['output_identities']]
    assert all((p.read_bytes(), p.stat().st_mtime_ns) == data for p, data in protected.items())


@pytest.mark.parametrize('corruption', ['source', 'output', 'pose', 'missing-object', 'map',
                                      'runtime', 'protocol', 'binding', 'source-group', 'proxy-output'])
def test_incomplete_changed_or_unbound_io_receipts_never_add_an_identity_group(receipt, corruption):
    source, path, proof, output, snapshot = receipt
    assert identity.groups(source)
    if corruption == 'source':
        snapshot.write_bytes(b'changed real source')
    elif corruption == 'output':
        with output.open('ab') as stream:
            stream.write(b'changed controlled output')
    elif corruption == 'pose':
        proof['output_identities']['First']['placement']['base'][0] = .001
    elif corruption == 'missing-object':
        del proof['output_identities']['Second']
    elif corruption == 'map':
        proof['object_mapping']['Second'] = 'Copy0'
    elif corruption == 'runtime':
        proof['runtime'] = {}
    elif corruption == 'protocol':
        proof['protocol'] = 'unverified-normalizer'
    elif corruption == 'binding':
        source['native_snapshot_binding']['verified_frozen_identity'] = False
    elif corruption == 'source-group':
        source['frozen_geometry_identities']['Second']['shape_fingerprint'] = 'other-version'
    else:
        with zipfile.ZipFile(output, 'w') as archive:
            archive.writestr('Document.xml', '<Document><Objects><Object name="Copy0" type="Part::Feature" />'
                '<Object name="Copy1" type="Part::Feature" /></Objects><Property name="Proxy" /></Document>')
        proof['output_sha256'] = identity.sha(output)
    path.write_text(json.dumps(proof), encoding='utf-8')
    assert identity.groups(source) == []


def test_legacy_incomplete_receipt_is_not_upgraded_from_shape_fingerprints_alone(receipt):
    source, _, _, _, _ = receipt
    source.pop('frozen_geometry_identities')
    assert identity.read_proof(source) is None
    with pytest.raises(ValueError, match='完整'):
        identity.descriptor(source)


@pytest.mark.parametrize('problem', [None, 'unregistered', 'manifest-sha', 'subset', 'mixed',
                                   'modified', 'basis', 'uid', 'source-signature'])
def test_analysis_reuses_only_explicit_same_complete_registered_group(receipt, problem):
    from tianix_solver_mcp import engineering
    source, _, proof, _, snapshot = receipt
    record = dict(document=source['document'], path=source['path'], objects=source['objects'],
                  identities=deepcopy(source['geometry_identities']), signature=source['geometry_signature'],
                  placement_basis='global')
    actual = deepcopy(proof['output_identities'])
    if problem == 'subset':
        record['objects'] = ['First']
        record['identities'] = {'First': record['identities']['First']}
        record['signature'] = identity.digest(record['identities'])
    elif problem == 'mixed':
        actual['Second'] = source['geometry_identities']['Second']
    elif problem == 'modified':
        actual['First']['shape_fingerprint'] = 'edited-real-shape'
    elif problem == 'basis':
        record['placement_basis'] = 'local'
    elif problem == 'uid':
        record['document_uid'], source['document_uid'] = 'actual-native-uid', 'different-native-uid'
    elif problem == 'source-signature':
        record['signature'] = 'unverified-original-digest'
    document = dict(documents=[dict(name='RestoredName', path=source['path'], uid='actual-native-uid',
        features=[dict(name=n, shape_fingerprint=v['shape_fingerprint'], global_placement=v['placement'],
                       placement=v['placement']) for n, v in actual.items()])])
    manifest = snapshot.parent / 'registered-manifest.json'
    manifest.write_text(json.dumps(dict(source=source)), encoding='utf-8')
    registered = [dict(manifest_path=str(manifest), sha256=identity.sha(manifest))]
    if problem == 'manifest-sha':
        registered[0]['sha256'] = 'different-manifest-version'
    if problem == 'unregistered':
        registered = []
    assert engineering._source_freshness(snapshot.parent, [record], document, registered)[0] == (
        'current' if problem is None else 'stale')
