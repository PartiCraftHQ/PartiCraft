"""Offline input preparation: preserve parameters without claiming a solver run."""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

from tianix_solver_sdk.workspace import atomic_json
from .input_yaml import load_native_yaml


_FALLBACK_UNIFIED_CASE_SCHEMA = {
    'title': 'Unified GPU MPM case',
    'type': 'object',
    'additionalProperties': False,
    'required': ['schema_version', 'grid', 'loads', 'time'],
    'properties': {
        'schema_version': {'enum': [1, '1', '1.0', '1.1', 1.1]},
        'solver': {'const': 'coupled'},
        'name': {'type': 'string', 'minLength': 1},
        'grid': {
            'type': 'object',
            'required': ['kind'],
            'properties': {
                'kind': {'enum': ['uniform', 'orthogonal', 'rectilinear', 'octree']},
                'cells': {'type': 'array', 'minItems': 3, 'maxItems': 3, 'items': {'type': 'integer', 'minimum': 1}},
                'lengths_m': {'type': 'array', 'minItems': 3, 'maxItems': 3, 'items': {'type': 'number', 'exclusiveMinimum': 0}},
                'origin_m': {'type': 'array', 'minItems': 3, 'maxItems': 3, 'items': {'type': 'number'}},
                'axes_m': {'type': 'object'},
                'max_level': {'type': 'integer', 'minimum': 0, 'maximum': 12},
                'refinement': {'type': 'array', 'items': {'type': 'object'}},
                'particle_refinement': {'type': 'array', 'items': {'type': 'object'}},
                'adapt': {'type': ['object', 'boolean']},
                'cut_cell_seeding': {'type': ['object', 'boolean']},
            },
        },
        'loads': {
            'type': 'object',
            'properties': {
                'gravity_m_s2': {'type': 'array', 'minItems': 3, 'maxItems': 3, 'items': {'type': 'number'}},
                'gravity_ramp_s': {'type': 'number', 'minimum': 0},
                'surface_pressures': {'type': 'array', 'items': {'type': 'object'}},
                'geostatic': {'type': 'object'},
            },
        },
        'time': {
            'type': 'object',
            'required': ['end_s'],
            'properties': {
                'end_s': {'type': 'number', 'minimum': 0},
                'initial_dt_s': {'type': 'number', 'exclusiveMinimum': 0},
                'min_dt_s': {'type': 'number', 'exclusiveMinimum': 0},
                'max_dt_s': {'type': 'number', 'exclusiveMinimum': 0},
            },
        },
        'mpm': {'type': ['object', 'null']},
        'fluid': {'type': ['object', 'null']},
        'rigids': {'type': 'array', 'items': {'type': 'object'}},
        'coupling': {'type': ['object', 'null']},
        'boundary': {'type': 'object'},
        'stages': {'type': 'array', 'items': {'type': 'object'}},
        'output': {'type': 'object'},
        'advanced': {'type': 'object'},
        'extensions': {'type': 'object'},
    },
}


def find_public_case_schema_path() -> Path | None:
    """Locate the open-source contract mirror contracts/solver_public/case.schema.json."""
    rel = Path('contracts') / 'solver_public' / 'case.schema.json'
    candidates: list[Path] = []
    for env_key in ('PARTICRAFT_STUDIO_ROOT', 'PARTICRAFT_RUNTIME_ROOT'):
        raw = os.environ.get(env_key)
        if raw:
            base = Path(raw).resolve()
            candidates.append(base / rel)
            for parent in base.parents[:4]:
                candidates.append(parent / rel)
    here = Path(__file__).resolve()
    for parent in here.parents[:8]:
        candidates.append(parent / rel)
    seen: set[Path] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        if candidate.is_file():
            return candidate
    return None


def load_public_unified_case_schema() -> dict:
    """Load the authoritative synced UnifiedCase JSON schema without solver source imports."""
    path = find_public_case_schema_path()
    if path is not None:
        return json.loads(path.read_text(encoding='utf-8'))
    return copy.deepcopy(_FALLBACK_UNIFIED_CASE_SCHEMA)


def build_unified_preparation_schema(case_schema: dict | None = None) -> dict:
    """Wrap the UnifiedCase parameter schema in the preparation document envelope.

    Hoists ``$defs`` to the wrapper root so internal JSON Pointer refs such as
    ``#/$defs/udf_spec`` and ``#/$defs/tier1_scalar`` resolve identically to the
    standalone ``case.schema.json``.
    """
    raw = copy.deepcopy(case_schema if case_schema is not None else load_public_unified_case_schema())
    defs = raw.pop('$defs', None)
    raw.pop('$schema', None)
    schema = {
        '$schema': 'https://json-schema.org/draft/2020-12/schema',
        'type': 'object',
        'required': ['parameters'],
        'properties': {
            'parameters': raw,
            'assets': {'type': 'array', 'items': {'type': 'object'}},
            'assumptions': {'type': 'array', 'items': {'type': 'string'}},
        },
    }
    if isinstance(defs, dict) and defs:
        schema['$defs'] = defs
    return schema


UNIFIED_CASE_PREPARATION_SCHEMA = build_unified_preparation_schema()


def output_tool_schema():
    # Describe the public options without adding tool-side validation rules.
    output = UNIFIED_CASE_PREPARATION_SCHEMA['properties']['parameters']['properties']['output']
    keys = output.get('properties', {})
    minimum = keys.get('frame_count', {}).get('minimum', 2)
    hints = {
        'frame_count': f'整数≥{minimum}，禁用every_steps',
        'time_interval': '正秒数，与frame_count互斥',
        'csv_history': '省略或 true',
        'write_vtu': '另写VTU',
        'contact_csv_stride': '正整数，仅刚体接触CSV步频',
        'dir': '仅旧本地输入',
    }
    # The offline fallback has no per-key schema. Keep it permissive as before.
    return {'type': 'object', 'description': '默认调度可省。' + '。'.join(
        f'{key} {hint}' for key, hint in hints.items() if not keys or key in keys) + '。'}


def _is_unified_case(parameters: dict) -> bool:
    return (
        parameters.get('schema_version') in (1, '1', '1.0', 1.0, '1.1', 1.1)
        and any(k in parameters for k in ('grid', 'mpm', 'fluid', 'rigids', 'stages', 'loads'))
        and parameters.get('solver') in (None, 'coupled')
    )


def prepare(root, client, state, args, *, save_source=False, default_cadence=False):
    from jsonschema import Draft202012Validator
    from . import integration_tools as tools

    descriptor = client.solvers()['solvers'][0]
    profile = tools._profile(descriptor)
    parameters = args.get('parameters')
    if parameters is None:
        parameters = load_native_yaml(args.get('input_yaml', ''))
    if not isinstance(parameters, dict):
        raise ValueError('求解输入必须是完整参数对象。')
    # No automatic CFL/default/material changes in a reference-only preparation.
    document = dict(parameters=parameters, assets=args.get('assets', []), assumptions=args.get('assumptions', []))
    if _is_unified_case(parameters) and descriptor.get('solver', {}).get('id') != tools.UNIFIED_SOLVER_ID:
        schema = build_unified_preparation_schema()
        raw_schema = json.dumps(schema, sort_keys=True).encode('utf8')
        solver_meta = {'id': tools.UNIFIED_SOLVER_ID, 'version': '1.0.0', 'build': 'prepared-unified', 'descriptor_revision': descriptor['revision']}
        profile_meta = {'id': 'mpm.unified.case', 'version': '1.0.0', 'schema_sha256': hashlib.sha256(raw_schema).hexdigest()}
    else:
        schema = json.loads(client.artifact_content(profile['schema']['artifact_id']))
        solver_meta = {**descriptor['solver'], 'descriptor_revision': descriptor['revision']}
        profile_meta = dict(id=profile['id'], version=profile['version'], schema_sha256=profile['schema']['sha256'])
    issues = [dict(code='SCHEMA_VALIDATION', path=list(error.absolute_path), message=error.message)
              for error in Draft202012Validator(schema).iter_errors(document)]
    identity = 'preparation-' + uuid4().hex
    target = root / 'inputs' / (identity + '.json')
    envelope = dict(protocol_version='1.0.0', solver=solver_meta,
                    profile=profile_meta,
                    operation_id=args.get('operation_id', 'solve'), document=document,
                    required_features=args.get('required_features', []))
    atomic_json(target, envelope)
    extra = tools._save_source_input(root, args['filename'], args.get('input_yaml')) if save_source and 'filename' in args else {}
    state.pop('validation_id', None)
    state.pop('idempotency_key', None)
    state.update(preparation_id=identity, input_path=str(target), prepared_input=True)
    tools._save(root, state)
    corrections = tools.diagnose_common_parameter_mistakes(parameters) if issues else []
    warning = None
    if not issues and not default_cadence and _is_unified_case(parameters):
        warning = tools._snapshot_override_warning(parameters)
    return dict(ok=not issues, status='prepared' if not issues else 'invalid', preparation_id=identity,
                input_path=str(target), input_sha256=hashlib.sha256(target.read_bytes()).hexdigest(), issues=issues,
                **({'field_corrections': corrections} if corrections else {}),
                validation_scope='published_json_schema_only', solver_validation='not_run', submission_available=False,
                **({'warnings': [warning]} if warning else {}),
                summary='输入文件已保留并完成本地结构检查；当前未安装求解器，未执行数值前置校验，也未提交计算。'
                        + (warning['message'] if warning else ''), **extra)
