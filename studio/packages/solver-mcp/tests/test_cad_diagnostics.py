from tianix_solver_mcp.cad_diagnostics import ISSUE, summarize


def record(name, **extra):
    return dict(part_id=name, role='deformable', prepared=dict(sha256='a' * 64,
                asset_path='inputs/cad-assets-X/particles.npz', **extra))


def test_candidates_and_boundary_only_are_not_strict_interior_samples():
    event = dict(solid_index=0, axis=2, issue=ISSUE, level_mm=-1.5)
    a = record('a', unsampled_solid_indices=[1, 2, 2], no_candidate_solid_indices=[1],
               loft_section_warnings=[event, event, dict(event, level_mm=0)])
    b = dict(a, part_id='b')
    result = summarize([a, a, b])
    assert result['unsampled_solid_count'] == 4 and result['no_candidate_solid_count'] == 2
    assert result['section_group_count'] == 2 and result['section_level_count'] == 4
    assert [row['part_id'] for row in result['parts']] == ['a', 'b']
    assert result['sections'][1]['levels_mm'] == [-1.5, 0]
    assert result['parts'][0]['receipt'] == 'inputs/cad-assets-X/receipt.json'


def test_owned_boundary_coverage_and_legacy_mix():
    a = record('a', unsampled_solid_indices=[], no_candidate_solid_indices=[],
               boundary_only_solid_indices=[1], no_strict_interior_solid_indices=[1])
    b = record('b', unsampled_solid_indices=[0], no_candidate_solid_indices=[0],
               boundary_only_solid_indices=list(range(1, 11)), no_strict_interior_solid_indices=list(range(11)))
    result = summarize([a, a, b])
    assert result['sampling_basis'] == 'assigned_before_rigid_exclusion'
    assert result['unsampled_solid_count'] == result['no_candidate_solid_count'] == 1
    assert result['boundary_only_solid_count'] == 11
    assert result['no_strict_interior_solid_count'] == 12
    assert result['parts'][0]['unsampled_solid_count'] == 0
    assert len(result['parts'][1]['boundary_only_solid_indices']) == 8
    assert summarize([a])['severity'] == 'warning'
    for old in [record('old', unsampled_solid_indices=[0]),
                record('bad', unsampled_solid_indices=[0], boundary_only_solid_indices=[0],
                       no_strict_interior_solid_indices=[0])]:
        mixed = summarize([a, old])
        assert mixed['unsampled_solid_count'] == 1
        assert 'no_strict_interior_solid_count' not in mixed
        assert 'boundary_only_solid_count' not in mixed
        assert mixed['parts'][0]['boundary_only_solid_count'] == 1


def test_old_receipts_unknown_subset_and_bounded_detail():
    assert not summarize([record('old')])
    assert summarize([record('clear', unsampled_solid_indices=[])]) == {'unsampled_solid_count': 0}
    rows = [record(str(n), unsampled_solid_indices=list(range(100))) for n in range(100)]
    result = summarize([*rows, record('unknown')])
    assert result['sampling_partial'] and result['unsampled_solid_count'] == 10000
    assert 'no_candidate_solid_count' not in result
    assert len(result['parts']) == len(result['parts'][0]['unsampled_solid_indices']) == 8



def test_draft_evidence_requires_exact_asset_and_workspace(tmp_path):
    import hashlib
    from tianix_solver_mcp import integration_tools as tools

    path = tmp_path / 'inputs' / 'case.json'
    assets = [dict(role='x', artifact_id='id', sha256='a' * 64)]
    params = dict(grid={})
    tools.atomic_json(path, dict(assets=assets, parameters=params))
    state = dict(workspace_id='one')
    diag = summarize([record('a', unsampled_solid_indices=[0])])
    draft = dict(**tools._draft_workspace(tmp_path, state), assets=assets,
                 input_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), cad_diagnostics=diag)
    state['cad_drafts'] = {str(path): draft}
    assert tools._check_draft_assets(tmp_path, state, params, assets) == diag
    assert not tools._check_draft_assets(tmp_path, state, params, [dict(assets[0], artifact_id='other')])
    state['workspace_id'] = 'two'
    assert not tools._check_draft_assets(tmp_path, state, params, assets)
