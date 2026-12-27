"""Content checks shared by the input preview producer and the CAD reader."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

# Bump for changes to grid, seed, phase, boundary or rigid generation semantics.
# Independent of the application's version and the generic discretization schema.
ALGORITHM_VERSION = 'unified-input/7'
INVALID = '求解输入预览已过期或与冻结输入不符，请重新打开输入预览或重新校验。'
CACHE_ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError)
PREVIEW_WARNING_CODES = frozenset({
    'SEED_GEOMETRY_UNVERIFIED', 'THIN_PART_UNDER_RESOLVED', 'RESOURCE_ESTIMATE_UNCERTAIN',
    'PORT_UNDER_RESOLVED', 'RIGID_OUTSIDE_DOMAIN', 'OUTPUT_OPTION_UNAVAILABLE', 'LEGACY_PRE_V1_MIGRATED',
})


def digest(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def receipt_path(root, validation_id):
    name = hashlib.sha256(validation_id.encode()).hexdigest() + '.json'
    return root / '.solver-integration' / 'input-previews' / name


def _local(root, name):
    path = root / name
    if not path.is_relative_to(root) or path.resolve(strict=True) != path or not path.is_file():
        raise ValueError(INVALID)
    return path


def _bindings(assets):
    roles = {}
    for asset in assets:
        role, artifact, sha = asset['role'], asset['artifact_id'], asset['sha256']
        if (not isinstance(role, str) or not role or role in roles or not isinstance(artifact, str)
                or not artifact or not re.fullmatch('[0-9a-f]{64}', sha)):
            raise ValueError(INVALID)
        roles[role] = (artifact, sha)
    return roles


def seed_warnings(*sources):
    """Preserve complete validation notices. Equal codes and pointers can describe different stages."""
    notices = []
    for source in sources:
        for key in ('warnings', 'issues'):
            items = source.get(key)
            if not isinstance(items, list):
                continue
            for item in items:
                if (isinstance(item, dict) and isinstance(item.get('code'), str) and item['code'] in PREVIEW_WARNING_CODES
                        and item.get('severity') == 'warning' and isinstance(item.get('message'), str)
                        and item['message'].strip() and item not in notices):
                    notices.append(item)
    return notices


def frozen_seed_warnings(frozen, data):
    # Without a verified effective artifact, data is the user-supplied document.
    if frozen.get('effective_parameters'):
        return seed_warnings(frozen, data)
    return seed_warnings(frozen)


def frozen_source(root, validation_id, record, *, workspace_id=None):
    """Use only the validated document and its exact effective-parameter bytes."""
    try:
        root = root.resolve()
        frozen = record['frozen_input']
        envelope = json.loads(_local(root, record['input_path']).read_bytes())
        document = envelope['document']
        assets = document.get('assets', [])
        if (frozen['validation_id'] != validation_id or digest(document) != frozen['document_sha256']
                or not isinstance(assets, list) or assets != frozen['assets']):
            raise ValueError(INVALID)
        roles = _bindings(assets)
        solver = record.get('solver') or envelope['solver']
        descriptors = [item for item in (solver, envelope.get('solver'), frozen.get('solver')) if item]
        for key in ('id', 'version', 'build', 'descriptor_revision'):
            if key != 'descriptor_revision' and key in solver and any(item.get(key) != solver[key] for item in descriptors):
                raise ValueError(INVALID)
            values = {item[key] for item in descriptors if key in item}
            if key == 'descriptor_revision' and frozen.get(key):
                values.add(frozen[key])
            if len(values) > 1:
                raise ValueError(INVALID)
        effective = frozen.get('effective_parameters')
        data = document
        if effective is not None or record.get('effective_parameters_path'):
            raw = _local(root, record['effective_parameters_path']).read_bytes()
            if hashlib.sha256(raw).hexdigest() != effective['sha256']:
                raise ValueError(INVALID)
            data = json.loads(raw)
            if 'asset_bindings' in data and _bindings(data['asset_bindings']) != roles:
                raise ValueError(INVALID)
        params = data['parameters']
        identity = dict(validation_id=validation_id, solver_id=solver['id'], solver_sha256=digest(solver),
                        input_digest=frozen.get('input_digest'), descriptor_revision=frozen.get('descriptor_revision'),
                        document_sha256=frozen['document_sha256'], assets_sha256=digest(assets),
                        effective_parameters_sha256=(effective or {}).get('sha256'),
                        input_sha256=hashlib.sha256(json.dumps(params, sort_keys=True, ensure_ascii=False,
                                                               allow_nan=False).encode()).hexdigest())
        # Only verified effective bytes and this validation's own frozen record are evidence.
        # Never read warnings from the raw document, a current alias or a previous tool summary.
        notices = frozen_seed_warnings(frozen, data)
        diagnostics = frozen.get('cad_diagnostics')
        if diagnostics:
            identity['cad_diagnostics_sha256'] = digest(diagnostics)
            identity['project_sha256'] = digest([str(root), workspace_id, record['input_path']])
        if notices:
            for source in (record, frozen, envelope):
                if (source.get('workspace_id', workspace_id) != workspace_id
                        or source.get('validation_id', validation_id) != validation_id
                        or source.get('input_digest', identity['input_digest']) != identity['input_digest']):
                    raise ValueError(INVALID)
            resolved = frozen.get('resolved_input')
            if resolved or record.get('resolved_input_path'):
                raw = _local(root, record['resolved_input_path']).read_bytes()
                snapshot = json.loads(raw)
                if (hashlib.sha256(raw).hexdigest() != resolved['sha256']
                        or resolved['sha256'] != frozen['input_digest']
                        or digest(snapshot['document']) != frozen['document_sha256']
                        or snapshot['solver'] != envelope['solver']
                        or (effective and snapshot['native_input'] != data['native_input'])):
                    raise ValueError(INVALID)
            # Keep the old binding byte-for-byte when there is no seed evidence.
            identity['seed_warnings_sha256'] = digest(notices)
            identity['project_sha256'] = digest([str(root), workspace_id, record['input_path']])
            identity['envelope_sha256'] = digest(envelope)
        return data, identity
    except CACHE_ERRORS as exc:
        raise ValueError('无法核实已校验输入、有效参数资产或冻结摘要，请重新校验；未改变当前视图。') from exc


def seal(manifest, binding):
    manifest['preview_algorithm_version'] = ALGORITHM_VERSION
    manifest['preview_binding'] = binding
    manifest['preview_result_sha256'] = digest(manifest)


def _verify_files(directory, manifest, *, full):
    grid, particles = manifest['grid'], manifest.get('particles')
    files = [grid['axes'][axis] for axis in 'xyz']
    if grid['kind'] == 'octree':
        files.extend(grid[key] for key in ('leaf_lower', 'leaf_size', 'leaf_level'))
    if particles:
        files.extend([particles['positions'], particles['phase_ids']])
    for rigid in manifest.get('rigids', []):
        files.extend([rigid['vertices'], rigid['triangles']])
    artifacts = manifest['artifact_identity']
    if len(files) != len(artifacts) or set(files) != set(artifacts):
        raise ValueError(INVALID)
    for name in files:
        if Path(name).name != name or not name.endswith('.npy'):
            raise ValueError(INVALID)
        path = _local(directory, name)
        item = artifacts[name]
        if path.stat().st_size != item['bytes']:
            raise ValueError(INVALID)
        if full:
            with path.open('rb') as stream:
                if hashlib.file_digest(stream, 'sha256').hexdigest() != item['sha256']:
                    raise ValueError(INVALID)


def verify_result(path, manifest, binding, *, full=True):
    source = manifest['source']
    result = dict(manifest)
    sha = result.pop('preview_result_sha256')
    if (manifest['preview_algorithm_version'] != ALGORITHM_VERSION or manifest['preview_binding'] != binding
            or source['kind'] != 'solver_input' or manifest['role'] != 'solver_input_preview'
            or manifest['schema_version'] != 'particraft-discretization/v1' or manifest['units'] != 'm'
            or digest(result) != sha):
        raise ValueError(INVALID)
    if binding and any(source[key] != binding[key] for key in ('validation_id', 'input_sha256')):
        raise ValueError(INVALID)
    diagnostics = manifest.get('cad_diagnostics')
    if binding and (digest(diagnostics) if diagnostics else None) != binding.get('cad_diagnostics_sha256'):
        raise ValueError(INVALID)
    notices = seed_warnings(manifest)
    if (digest(notices) if notices else None) != (binding or {}).get('seed_warnings_sha256'):
        raise ValueError(INVALID)
    _verify_files(path.parent, manifest, full=full)


def committed(root, view, binding, *, full=True):
    """A receipt points at one immutable directory. Never discover it by mtime."""
    root = root.resolve()
    fields = dict(view)
    stamp = fields.pop('receipt_sha256')
    if (stamp != digest(fields) or view['validation_id'] != binding['validation_id']
            or view['preview_algorithm_version'] != ALGORITHM_VERSION or view['preview_binding'] != binding):
        raise ValueError(INVALID)
    path = _local(root, view['manifest_path'])
    if (path.name != 'manifest.json' or path.parent.parent != root / 'discretization'
            or path.relative_to(root).as_posix() != view['manifest_path']):
        raise ValueError(INVALID)
    raw = path.read_bytes()
    manifest = json.loads(raw)
    if (hashlib.sha256(raw).hexdigest() != view['manifest_sha256']
            or manifest['preview_result_sha256'] != view['preview_result_sha256']
            or view.get('cad_diagnostics') != manifest.get('cad_diagnostics')
            or view.get('warnings', []) != seed_warnings(manifest)):
        raise ValueError(INVALID)
    verify_result(path, manifest, binding, full=full)
    return path, manifest


def check_display(root, path, manifest, *, full=True):
    """A direct layer request must not bypass the current validation receipt."""
    try:
        root = root.resolve()
        if (manifest.get('dataset_role') == 'independent_discretization'
                and manifest['source'].get('solver_id') == 'mpm.implicit.solid'):
            return
        binding = manifest['preview_binding']
        if binding is None:  # Standalone preview of an explicit, unvalidated input.
            state_path = root / '.solver-integration/state.json'
            source = manifest['source']
            state = json.loads(state_path.read_bytes()) if state_path.exists() else {}
            if source['validation_id'] in state.get('validations', {}):
                raise ValueError(INVALID)
            draft = state.get('cad_drafts', {}).get(source.get('input_path'), {})
            if manifest.get('cad_diagnostics') or draft.get('cad_diagnostics'):
                draft_path = _local(root, source['input_path'])
                raw = draft_path.read_bytes()
                if (draft['directory'] != str(root) or draft.get('workspace_id') != state.get('workspace_id')
                        or draft['input_sha256'] != hashlib.sha256(raw).hexdigest()
                        or source['validation_id'] != 'unified-input-' + draft['input_sha256']
                        or json.loads(raw)['assets'] != draft['assets']
                        or draft.get('cad_diagnostics') != manifest['cad_diagnostics']):
                    raise ValueError(INVALID)
            verify_result(path, manifest, None, full=full)
            return
        vid = binding['validation_id']
        state = json.loads(_local(root, '.solver-integration/state.json').read_bytes())
        _, expected = frozen_source(root, vid, state['validations'][vid], workspace_id=state.get('workspace_id'))
        view = json.loads(_local(root, receipt_path(root, vid)).read_bytes())
        target, saved = committed(root, view, expected, full=full)
        if target != path or saved != manifest:
            raise ValueError(INVALID)
    except CACHE_ERRORS as exc:
        raise ValueError(INVALID) from exc
