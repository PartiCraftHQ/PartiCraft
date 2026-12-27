"""Distribution facts and immutable input documentation, never a solver."""
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

from .integration import SolverIntegrationError
from .workspace import atomic_json, read_json_resilient

MISSING_ENVIRONMENT = '暂时缺乏计算环境，无法运行。模型、网格、粒子和已准备的输入文件均已保留。'


def preprocessing_only():
    return os.environ.get('PARTICRAFT_EDITION') == 'preprocessing'


def unavailable():
    return dict(ok=False, code='COMPUTE_ENVIRONMENT_MISSING', status='unavailable',
                message=MISSING_ENVIRONMENT, summary=MISSING_ENVIRONMENT,
                retryable=False, submission_available=False)


class ReferenceClient:
    """Read published schemas and keep draft assets locally without public IDs.

    These references describe an input format, not an installed engine or a
    successful solver validation. No service or numerical package is imported.
    """
    def __init__(self, root=None):
        self.root = Path(root).resolve() if root is not None else None
        self.workspace_id = 'prepared-workspace-' + hashlib.sha256(str(self.root).encode()).hexdigest()[:24]
        self.reference = Path(os.environ['PARTICRAFT_RUNTIME_ROOT']) / 'solver-reference'
        self.manifest = read_json_resilient(self.reference / 'reference-manifest.json', strict=True)

    def read(self, relative):
        path = (self.reference / relative).resolve()
        if not path.is_relative_to(self.reference.resolve()):
            raise ValueError('输入格式资料路径无效。')
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != self.manifest['files'].get(relative):
            raise ValueError('输入格式资料摘要不匹配，未继续使用。')
        return raw

    def protocol(self):
        return dict(protocol_version='1.0.0', edition='preprocessing', submission_available=False,
                    evidence='bundled_published_reference', message=MISSING_ENVIRONMENT)

    def solvers(self):
        descriptor = json.loads(self.read('capabilities.json'))
        descriptor['availability'] = dict(state='unavailable', execution_available=False,
                                           message=MISSING_ENVIRONMENT, evidence='reference_only')
        return dict(solvers=[descriptor])

    def profile(self, *, section=None, sections=None, view=None):
        descriptor = self.solvers()['solvers'][0]
        profiles = descriptor.get('input_profiles') or []
        schema_doc = {}
        if profiles and isinstance(profiles[0], dict) and isinstance(profiles[0].get('schema'), dict):
            ref = profiles[0]['schema']
            raw = self.artifact_content(ref['artifact_id'], ref.get('sha256'))
            schema_doc = json.loads(raw.decode('utf-8'))
        props_root = schema_doc.get('properties', {}).get('parameters', schema_doc) if isinstance(schema_doc, dict) else {}
        props = props_root.get('properties', {}) if isinstance(props_root, dict) else {}
        unified_sections = {
            'schema_version': {'enum': [1, '1', '1.0', '1.1', 1.1]},
            'grid': {'type': 'object', 'required': ['kind'], 'keys': ['kind', 'origin_m', 'lengths_m', 'cells', 'max_level', 'axes_m', 'adapt']},
            'mpm': {'type': 'object', 'keys': ['material', 'initial', 'regions', 'contact']},
            'fluid': {'type': 'object', 'keys': ['material', 'initial', 'regions', 'free_surface', 'rigid_boundary']},
            'coupling': {'type': 'object', 'keys': ['porosity', 'permeability_m2', 'forchheimer_per_m', 'grain_diameter_m', 'drag_model']},
            'rigids': {'type': 'array', 'item_keys': ['id', 'mesh', 'initial_pose', 'motion', 'friction_coefficient']},
            'boundary': {'type': 'object', 'keys': ['walls', 'faces', 'inlets', 'outlets', 'seepage_faces', 'fluxes']},
            'loads': {'type': 'object', 'keys': ['gravity_m_s2', 'gravity_ramp_s', 'geostatic']},
            'stages': {'type': 'array', 'item_keys': ['name', 'duration_s', 'reset_displacement', 'excavate_regions', 'boundary']},
            'time': {'type': 'object', 'required': ['end_s'], 'keys': ['end_s', 'initial_dt_s', 'min_dt_s', 'max_dt_s']},
            'output': {'type': 'object', 'keys': ['frame_count', 'solid_field_variables']},
        }
        merged_props = {**unified_sections, **props}
        requested = str(section or '').strip()
        if not requested and sections:
            parts = [s.strip() for s in str(sections).split(',') if s.strip()]
            return dict(
                edition='preprocessing',
                submission_available=False,
                solver=descriptor.get('solver'),
                level='L1',
                sections={p: merged_props.get('mpm' if p == 'solid' else p, {}) for p in parts},
            )
        if requested in ('', 'summary'):
            return dict(
                edition='preprocessing',
                submission_available=False,
                solver=descriptor.get('solver'),
                level='L0',
                section='summary',
                top_level_sections=list(merged_props),
                required_top_level=['schema_version', 'grid', 'loads', 'time'],
                view=view or 'compact',
            )
        if requested == 'coupled':
            coupled_keys = [k for k in ('grid', 'mpm', 'fluid', 'coupling', 'rigids', 'boundary', 'loads', 'time') if k in merged_props]
            return dict(
                edition='preprocessing',
                submission_available=False,
                solver=descriptor.get('solver'),
                level='L1',
                section='coupled',
                coupled_sections=coupled_keys,
                schemas={k: merged_props[k] for k in coupled_keys},
            )
        canon = 'mpm' if requested == 'solid' else requested
        if canon not in merged_props:
            raise SolverIntegrationError(404, dict(code='SECTION_NOT_FOUND', message=f'未找到配置分节：{requested}', retryable=False))
        return dict(
            edition='preprocessing',
            submission_available=False,
            solver=descriptor.get('solver'),
            level='L1',
            section=requested,
            canonical_section=canon,
            schema=merged_props[canon],
        )

    def artifact_content(self, identity, sha256=None):
        descriptor = self.solvers()['solvers'][0]
        references = list(descriptor.get('discovery', {}).values())
        for profile in descriptor['input_profiles']:
            references.extend(profile[key] for key in ('schema', 'parameter_catalog'))
        reference = next((item for item in references if item['artifact_id'] == identity), None)
        if reference:
            relative = next((name for name, digest in self.manifest['files'].items()
                             if digest == reference['sha256']), None)
            if not relative:
                raise ValueError('安装包缺少所引用的输入格式资料。')
            raw = self.read(relative)
        elif self.root is not None:
            asset = self.artifact(identity)
            raw = Path(asset['path']).read_bytes()
            if hashlib.sha256(raw).hexdigest() != asset['sha256']:
                raise ValueError('本地准备资产已发生变化。')
        else:
            raise ValueError('找不到所引用的输入格式资料。')
        if sha256 and hashlib.sha256(raw).hexdigest() != sha256:
            raise ValueError('资产摘要不匹配。')
        return raw

    def upload_artifact(self, source, name=None, role='input', media_type='application/octet-stream'):
        raw = Path(source).read_bytes() if not isinstance(source, bytes) else source
        digest = hashlib.sha256(raw).hexdigest()
        identity = 'prepared-asset-' + uuid4().hex
        directory = self.root / '.solver-integration' / 'prepared-assets'
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / digest
        if not target.exists():
            target.write_bytes(raw)
        value = dict(artifact_id=identity, sha256=digest, size_bytes=len(raw), role=role,
                     media_type=media_type, name=name, path=str(target), registration='local_preparation')
        atomic_json(directory / (identity + '.json'), value)
        return value

    def artifact(self, identity):
        if not identity.startswith('prepared-asset-') or not identity[15:].isalnum():
            raise ValueError('当前引用不是本地准备资产。')
        directory = self.root / '.solver-integration' / 'prepared-assets'
        value = read_json_resilient(directory / (identity + '.json'), strict=True)
        if Path(value['path']).parent.resolve() != directory.resolve():
            raise ValueError('本地准备资产路径无效。')
        return value

    def __getattr__(self, name):
        def missing(*args, **kwargs):
            raise SolverIntegrationError(503, unavailable())
        return missing
