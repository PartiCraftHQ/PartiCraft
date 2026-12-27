"""Native import and retained model and region compatibility tools."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from . import server as shared
from .input_yaml import load_native_yaml
from .parameter_report import parameter_report
from . import native_import
from tianix_solver_sdk.workspace import atomic_json, contained


class ModelTools:
    def _spec_for(self, file_id, input_yaml):
        spec = super()._spec_for(file_id, input_yaml)
        state = shared._load_state()
        if self.use_particles:
            data = load_native_yaml(input_yaml)
            active = [phase for phase in ('particles', 'water') if data.get(phase, {}).get('enabled')]
            if len(active) != 1: raise ValueError('当前几何粒子集须对应一个明确的材料相；请为当前实体明确选择固体或流体')
            spec['particle_sets'] = {active[0]: state['particle_set_id']}
        return spec

    def _resolve_handle(self, value, key, label):
        handle = super()._resolve_handle(value, key, label)
        if handle != shared._load_state().get(key):
            raise ValueError('该对象不属于当前对话的当前状态，请切回对应对话后查看')
        return handle

    def _import_asset_path(self, value):
        from urllib.parse import unquote
        raw = str(value or '').strip().strip('\"\'')
        if raw.lower().startswith('file://'): raw = unquote(raw[7:])
        root = shared._project_root().resolve()
        path = (root / raw).resolve()
        allowed = [Path(name).resolve() for name in self.workflow().get('allowedImports', [])]
        if not path.is_relative_to(root) and path not in allowed:
            raise ValueError('文件不在当前对话内，也不是用户本轮已选择的附件。')
        return path

    def _geometry_attachment(self, value):
        return super()._geometry_attachment(str(self._import_asset_path(value)))

    def import_geometry(self, args):
        path, content = self._geometry_attachment(args.get('geometry_path'))
        return native_import.launch(shared._project_root(), path, content, args, 'import_geometry')

    def create_heightfield_solid(self, args):
        path = self._import_asset_path(args.get('heightfield_path'))
        if not path.is_file() or path.suffix.lower() != '.npz':
            raise ValueError('高度场源需为包含x、y、heights的NPZ文件。')
        return native_import.launch(shared._project_root(), path, path.read_bytes(), args, 'create_heightfield_solid')

    def create_model(self, args):
        state = shared._load_state()
        self.use_particles = bool(state.get('particle_set_id'))
        result = super().create_model({**args, '_skip_geometry_preview': self.use_particles})
        root = shared._project_root()
        input_yaml = str(args['input_yaml'])
        target = contained(root, 'inputs/current-model.yaml'); target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(input_yaml, encoding='utf8')
        particle_input = None
        if self.use_particles:
            particles = self.client.particle_set(state['particle_set_id'])
            particle_input = {key: particles[key] for key in ('spacing', 'count', 'units', 'boundary_conditions')}
            if particles.get('region_id'):
                region = self.client.region(particles['region_id'])
                particle_input['region_label'] = region['label']
                particle_input['definition'] = region['definition']
        ledger = dict(parameters=load_native_yaml(input_yaml), assumptions=args.get('assumptions', []))
        effective = result.pop('effective_parameters', None)
        if effective:
            # Boundary defaults are resolved by the same public service that
            # submits the job. Include them in the delivered parameter ledger.
            boundary = ledger['parameters'].setdefault('boundary', {})
            if 'fixed_planes' not in boundary and not any('wall_' + axis in boundary for axis in 'xyz'):
                boundary['fixed_planes'] = effective.get('boundary', {}).get('fixed_planes', [])
                ledger['assumptions'].append('求解域默认仅约束各面的法向速度，切向自由滑移；明确指定的出口保持开放。')
            result['actual_material'] = {'model': effective['material']['model']} if effective.get('particles', {}).get('enabled') else None
            atomic_json(root/'reports/求解器有效参数.json', effective)
            # Record physically significant defaults even when the AI omitted them.
            material_keys = ['model', 'density', 'E', 'nu', 'porosity']
            if effective.get('material', {}).get('model') in ('mohr_coulomb', 'drucker_prager', 'mohr_coulomb_cap'):
                material_keys += ['mc_phi_deg', 'mc_cohesion', 'mc_psi_deg', 'mc_tensile_strength']
            for section, keys in {'water': ('density','bulk_modulus','initial_velocity','viscosity'), 'material': material_keys}.items():
                active = ledger['parameters'].get('water' if section == 'water' else 'particles', {}).get('enabled')
                if active:
                    for key in keys:
                        if key in effective.get(section, {}):
                            ledger['parameters'].setdefault(section, {}).setdefault(key, effective[section][key])
        report = parameter_report(ledger['parameters'], ledger['assumptions'], particle_input)
        ledger.update(table=report['table'], rows=report['rows'], report_path=str(root/'reports/模型参数表.md'), report_link='[模型参数表](reports/模型参数表.md)', effective_parameters_link='[求解器有效参数](reports/求解器有效参数.json)')
        atomic_json(root/'reports/parameters.json', ledger)
        (root/'reports/模型参数表.md').write_text(report['document'], encoding='utf8')
        result['parameter_ledger'] = ledger
        return result

    def resolve_region(self, value):
        state = self.workflow()
        if value in (None, '', 'current'):
            refs = state.get('activeReferences', [])
            ids = state.get('display', {}).get('regionIds', []) if state.get('display') else []
            value = refs[-1]['regionId'] if refs else ids[-1] if ids else None
        if not value: raise ValueError('请先选面引用或创建区域')
        region = self.client.region(value)
        if region['geometry_id'] != state.get('geometryId'): raise ValueError('选区属于旧模型，请重新选择')
        return region

    def create_region(self, args):
        state = self.workflow()
        region = self.client.create_region(state['geometryId'], args['definition'], args['label'])
        self.workflow('/show', geometryId=state['geometryId'], regionIds=[region['region_id']])
        return dict(ok=True, summary='区域已保存并准备以黄色显示。', region_id=region['region_id'], face_count=len(region['face_ids']), definition=region['definition'])

    def show_region(self, args):
        state = self.workflow(); ids = [] if args.get('clear') else [self.resolve_region(args.get('region_id'))['region_id']]
        self.workflow('/show', geometryId=state['geometryId'], regionIds=ids)
        return dict(ok=True, summary='当前区域显示已更新。')

    def transform_geometry(self, args):
        state = shared._load_state()
        model = self.client.transform_geometry(state['geometry_id'], args['matrix'])
        return dict(ok=True, summary='已对当前实体进行精确变换，右侧将更新；旧选区和确认已失效。', geometry_summary=model['summary'], bounding_box=model['geometry']['bounding_box'])

    def prepare_particles(self, args):
        state = shared._load_state()
        if state.get('validation_id') and not args.get('spacing') and not state.get('particle_set_id'):
            preview = json.loads(self.client._request('GET', f"/v1/validations/{state['validation_id']}/particles")[1])
            count = preview['count']
        else:
            if not args.get('spacing'): raise ValueError('请根据实际几何厚度给出明确粒子间距')
            region = self.resolve_region(args['region_id']) if args.get('region_id') else None
            particles = self.client.particleize(state['geometry_id'], args['spacing'], region['region_id'] if region else None, args.get('units', 'm'))
            count = particles['count']
        display = self.workflow().get('display') or {}
        self.workflow('/show', geometryId=state['geometry_id'], regionIds=display.get('regionIds', []), particles=True)
        return dict(ok=True, summary=f'已生成 {count} 个真实初始化粒子，右侧可检查离散密度。', particle_count=count)

    def set_surface_boundary(self, args):
        state = shared._load_state(); region = self.resolve_region(args['region_id'])
        if not state.get('particle_set_id'): raise ValueError('请先对当前几何生成真实粒子')
        result = self.client.bind_boundary({**args, 'region_id': region['region_id'], 'particle_set_id': state['particle_set_id']})
        return dict(ok=True, summary='表面条件已映射到当前粒子，需要重新校验后提交。', boundary_conditions=result['boundary_conditions'])

    def run_project_script(self, args):
        root = shared._project_root()
        source = str(args['source']); name = Path(str(args.get('filename') or 'geometry.py')).name
        if not name.endswith('.py'): raise ValueError('脚本文件名必须以 .py 结尾')
        target = contained(root, 'scripts/'+name); target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source, encoding='utf8')
        env = {key: value for key, value in os.environ.items() if key.upper() in {'PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA'}}
        env['PYTHONIOENCODING'] = 'utf-8'
        for blas_key in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS'):
            env.setdefault(blas_key, '1')
        pkg_spec = importlib.util.find_spec('tianix_solver_mcp')
        pkg_locs = list(getattr(pkg_spec, 'submodule_search_locations', None) or []) if pkg_spec is not None else []
        pkg_parent = str(Path(pkg_locs[0]).resolve().parent) if pkg_locs else ''
        if pkg_parent and 'site-packages' not in pkg_parent.lower():
            env['PYTHONNOUSERSITE'] = '1'
            env['PYTHONPATH'] = pkg_parent
            cmd = [sys.executable, '-X', 'utf8', '-m', 'tianix_solver_mcp.project_script']
        else:
            cmd = [sys.executable, '-I', '-X', 'utf8', '-m', 'tianix_solver_mcp.project_script']
        process = subprocess.run(cmd, input=json.dumps(dict(root=str(root), source=source)), text=True, encoding='utf8', errors='replace', capture_output=True, timeout=35, cwd=root, env=env, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        from tianix_solver_sdk.error_sanitize import sanitize_public_error_text

        raw_stderr = (process.stderr or '').strip()
        try:
            result = json.loads(process.stdout.strip().splitlines()[-1])
        except (json.JSONDecodeError, IndexError):
            rc = int(process.returncode)
            rc_hex = f'0x{rc & 0xFFFFFFFF:08X}'
            stderr_tail = sanitize_public_error_text(raw_stderr[-2000:], max_chars=500) if raw_stderr else ''
            has_detail = False
            if rc != 0:
                has_detail = True
            elif stderr_tail:
                has_detail = True
            detail = f'（exit={rc} / {rc_hex}：{stderr_tail}）' if has_detail else ''
            raise ValueError(f'几何脚本未完成{detail}，请检查数组规模和公开表达式')
        if process.returncode != 0 and not result.get('error'):
            rc = int(process.returncode)
            rc_hex = f'0x{rc & 0xFFFFFFFF:08X}'
            stderr_tail = sanitize_public_error_text(raw_stderr[-2000:], max_chars=500) if raw_stderr else ''
            raise ValueError(f'几何脚本非零退出（exit={rc} / {rc_hex}）：{stderr_tail or "无错误详情"}')
        if result.get('error'):
            raise ValueError(sanitize_public_error_text(str(result['error'])))
        for asset in result.get('assets', []):
            if Path(asset).suffix in ('.obj', '.stl', '.ply'): self.import_geometry({'geometry_path': asset})
        return dict(ok=True, summary='项目脚本已执行，生成资产已保存。', assets=[str(Path(p).relative_to(root)) for p in result.get('assets', [])])
