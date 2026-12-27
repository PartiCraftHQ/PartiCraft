"""Persisted feature geometry creation, editing and topology selection."""
from __future__ import annotations

import json
import hashlib
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import shutil
import tempfile
from . import server as shared
from .feature_graph import FeatureGraphError, build_feature_mesh, normalize_feature_graph
from tianix_solver_sdk.workspace import contained
from .studio_mesh_manifest import _compound_partial_recompute_candidate, _feature_mesh_change_impact, _merge_partial_compound_mesh, _mesh_manifest
from .studio_mesh_worker import _format_gmsh_worker_error, _run_gmsh_worker_for_graph, _write_ascii_msh
from .studio_topology import _topology_migration_candidates
from .studio_abaqus_assets import _render_abaqus_part_asset, _render_abaqus_preview_deck


class GeometryTools:
    def create_cad_feature_graph(self, args):
        """Validate and materialize a solver-independent feature graph.

        The feature JSON remains the authoritative parametric source.  OBJ is
        only a display/interop derivative and is never used to silently replace
        an Abaqus input deck.
        """
        graph = normalize_feature_graph(args.get('model'))
        root = shared._project_root()
        for node in graph.features:
            if node.kind != 'import_cad':
                continue
            source = contained(root, str(node.parameters['path']))
            if source.parent != (root / 'models').resolve() or source.suffix.lower() not in {'.step', '.stp', '.iges', '.igs', '.brep'} or not source.is_file():
                raise ValueError(f'特征 {node.id} 的 CAD 文件必须存在于当前项目 models/ 目录')
        try:
            selected = (self.workflow().get('solver') or {}).get('adapter', 'mpm')
        except Exception:
            selected = 'mpm'
        mesh = None
        try:
            mesh, mesh_summary = build_feature_mesh(graph)
        except FeatureGraphError:
            if selected != 'abaqus':
                raise
            # Abaqus uses the exact OpenCASCADE volume path below.  A display
            # triangulation failure must not force a bounding-box downgrade or
            # prevent generation of a precise solid mesh.
            mesh_summary = {'result': graph.result, 'revision': graph.revision, 'units': graph.units,
                            'display_surface': 'unavailable; exact volume path will be used'}
        title = str(args.get('title') or '参数化几何模型').strip() or '参数化几何模型'
        # Keep solver-facing asset names ASCII.  Abaqus input processing on
        # Windows can reject non-ASCII *INCLUDE paths even though the local
        # filesystem and Python accept them.  Preserve readable ASCII titles
        # unchanged; non-ASCII titles receive a stable hash suffix so two
        # Chinese titles do not collapse onto the same generated asset.
        ascii_safe = ''.join(char if (('a' <= char <= 'z') or ('A' <= char <= 'Z')
                                     or ('0' <= char <= '9') or char in '-_') else '_'
                             for char in title)
        ascii_safe = re.sub(r'_+', '_', ascii_safe).strip('_')
        if any(ord(char) > 127 for char in title):
            ascii_safe = f"{ascii_safe[:48].strip('_') or 'feature-model'}-{hashlib.sha256(title.encode('utf8')).hexdigest()[:10]}"
        safe = ascii_safe[:80].strip('_') or 'feature-model'
        model_dir = root / 'models'
        model_dir.mkdir(parents=True, exist_ok=True)
        graph_path = model_dir / f'{safe}.feature.json'
        mesh_path = model_dir / f'{safe}.obj'
        graph_path.write_text(json.dumps({**graph.as_dict(), 'title': title}, ensure_ascii=False, indent=2), encoding='utf8')
        if mesh is not None:
            mesh.save(mesh_path)
        result = dict(ok=True, summary=f'已生成可重算的参数化几何“{title}”，特征修订 {graph.revision[:12]}。',
                      title=title, feature_revision=graph.revision, feature_file=str(graph_path.relative_to(root)).replace('\\', '/'),
                      model=graph.as_dict(),
                      mesh=mesh_summary,
                      named_regions=list(graph.named_regions),
                      features=[{'id': node.id, 'kind': node.kind, 'inputs': list(node.inputs)} for node in graph.features],
                      constraint_solutions={node.id: node.parameters.get('constraint_solution')
                                           for node in graph.features if node.parameters.get('constraint_solution')})
        if mesh is not None:
            result['geometry_file'] = str(mesh_path.relative_to(root)).replace('\\', '/')
        if selected == 'mpm':
            if mesh is None:
                raise ValueError('当前显示几何内核无法生成可登记的曲面网格')
            displayed = self.import_geometry({'geometry_path': str(mesh_path), 'title': title, 'units': graph.units})
            result['display'] = displayed
            result['summary'] += ' 右侧已登记显示。'
        elif selected == 'abaqus':
            mesh_size = float(args.get('mesh_size') or 0.01)
            if not mesh_size > 0:
                raise ValueError('Abaqus 体网格尺寸必须大于零')
            msh_path = model_dir / f'{safe}.msh'
            mesh_json_path = model_dir / f'{safe}.mesh.json'
            manifest_path = model_dir / f'{safe}.mesh.manifest.json'
            previous_mesh_for_migration = None
            if mesh_json_path.is_file():
                try:
                    candidate_mesh = json.loads(mesh_json_path.read_text(encoding='utf8'))
                    if isinstance(candidate_mesh, dict) and candidate_mesh.get('feature_revision') != graph.revision:
                        previous_mesh_for_migration = candidate_mesh
                except (OSError, json.JSONDecodeError):
                    previous_mesh_for_migration = None
            algorithm3d = int(args.get('algorithm3d') or 1)
            element_order = int(args.get('element_order') or 1)
            optimize = bool(args.get('optimize', True))
            cache_key = hashlib.sha256(json.dumps({
                'feature_revision': graph.revision, 'mesh_size': mesh_size,
                'algorithm3d': algorithm3d, 'element_order': element_order,
                'optimize': optimize, 'mesh_controls': list(graph.mesh_controls),
            }, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf8')).hexdigest()
            cache_status = 'miss'
            volume_mesh = None
            incremental_recompute = None
            reuse_manifest_arg = args.get('reuse_manifest')
            if bool(args.get('incremental_recompute', False)) and reuse_manifest_arg:
                reuse_relative = str(reuse_manifest_arg).replace('\\', '/')
                reuse_path = contained(root, reuse_relative if reuse_relative.startswith('models/') else f'models/{reuse_relative}')
                if reuse_path.parent != (root / 'models').resolve() or reuse_path.suffix.lower() != '.json' or not reuse_path.name.endswith('.mesh.manifest.json'):
                    raise ValueError('reuse_manifest 必须是当前项目 models/ 下的 .mesh.manifest.json')
                if not reuse_path.is_file():
                    raise ValueError(f'增量复用清单不存在：{reuse_relative}')
                try:
                    reuse_manifest = json.loads(reuse_path.read_text(encoding='utf8'))
                    reuse_mesh_path = reuse_path.with_name(reuse_path.name.replace('.mesh.manifest.json', '.mesh.json'))
                    reuse_msh_path = reuse_path.with_name(reuse_path.name.replace('.mesh.manifest.json', '.msh'))
                    reuse_mesh = json.loads(reuse_mesh_path.read_text(encoding='utf8')) if reuse_mesh_path.is_file() else None
                    impact = _feature_mesh_change_impact(graph, reuse_manifest)
                    changed = (impact or {}).get('recompute_plan', {}).get('changed_features', []) if impact else []
                    affected = (impact or {}).get('affected_features', []) if impact else []
                    affected_regions = (impact or {}).get('affected_regions', []) if impact else []
                    old_settings = reuse_manifest.get('mesh') if isinstance(reuse_manifest.get('mesh'), dict) else {}
                    settings_match = (float(old_settings.get('size')) == mesh_size
                                      and int(old_settings.get('algorithm3d')) == algorithm3d
                                      and int(old_settings.get('element_order')) == element_order
                                      and list(old_settings.get('mesh_controls') or []) == list(graph.mesh_controls))
                    # The first incremental path is intentionally conservative:
                    # features without old 3-D element ownership are outside
                    # the authoritative result closure, so editing them cannot
                    # change the existing volume mesh. Any result/region
                    # dependency falls back to a full OpenCASCADE evaluation.
                    old_element_tags = reuse_mesh.get('feature_element_tags', {}) if isinstance(reuse_mesh, dict) else {}
                    partial_candidate = None
                    partial_failure = None
                    if (impact and settings_match and isinstance(reuse_mesh, dict)
                            and reuse_msh_path.is_file()):
                        partial_candidate = _compound_partial_recompute_candidate(
                            graph, impact, reuse_mesh, reuse_manifest,
                            mesh_size, algorithm3d, element_order)
                    if partial_candidate is not None:
                        try:
                            branch_meshes: dict[str, dict[str, object]] = {}
                            with tempfile.TemporaryDirectory(prefix='particraft-partial-', dir=str(model_dir)) as temp_root:
                                temp_dir = Path(temp_root)
                                graph_payload = graph.as_dict()
                                for component in partial_candidate['changed_components']:
                                    branch_payload = dict(graph_payload)
                                    branch_payload['result'] = component
                                    closure = set(partial_candidate['branch_closures'].get(component, []))
                                    branch_payload['named_regions'] = [
                                        region for region in graph_payload.get('named_regions', [])
                                        if isinstance(region, dict)
                                        and str(region.get('feature') or component) in closure
                                    ]
                                    branch_msh = temp_dir / f'{component}.msh'
                                    branch_json = temp_dir / f'{component}.mesh.json'
                                    branch_meshes[component] = _run_gmsh_worker_for_graph(
                                        branch_payload, root, branch_msh, branch_json,
                                        mesh_size, algorithm3d, element_order, optimize)
                            volume_mesh = _merge_partial_compound_mesh(
                                reuse_mesh, branch_meshes, partial_candidate, graph)
                            _write_ascii_msh(volume_mesh, msh_path)
                            cache_status = 'partial_incremental_hit'
                            incremental_recompute = {
                                'status': 'partially_recomputed',
                                'source_manifest': str(reuse_path.relative_to(root)).replace('\\', '/'),
                                'source_feature_revision': reuse_manifest.get('feature_revision'),
                                'current_feature_revision': graph.revision,
                                'changed_features': list(changed),
                                'changed_components': list(partial_candidate['changed_components']),
                                'reused_components': list(partial_candidate['reused_components']),
                                'skipped_features': list(affected),
                                'scope': 'compound_independent_components',
                                'topology_requires_confirmation': True,
                            }
                        except (OSError, subprocess.SubprocessError, ValueError, KeyError,
                                TypeError, json.JSONDecodeError) as exc:
                            volume_mesh = None
                            partial_failure = str(exc)
                    safe_changed = all(not old_element_tags.get(str(feature_id)) for feature_id in changed)
                    can_reuse = bool(impact and impact.get('stale') and graph.result not in affected
                                     and not affected_regions and settings_match and safe_changed
                                     and isinstance(reuse_mesh, dict) and reuse_msh_path.is_file())
                    if can_reuse:
                        volume_mesh = dict(reuse_mesh)
                        volume_mesh['feature_revision'] = graph.revision
                        if reuse_msh_path.resolve() != msh_path.resolve():
                            shutil.copyfile(reuse_msh_path, msh_path)
                        cache_status = 'incremental_hit'
                        incremental_recompute = {
                            'status': 'reused',
                            'source_manifest': str(reuse_path.relative_to(root)).replace('\\', '/'),
                            'source_feature_revision': reuse_manifest.get('feature_revision'),
                            'current_feature_revision': graph.revision,
                            'changed_features': list(changed),
                            'skipped_features': list(affected),
                            'scope': 'unreferenced_features_without_volume_elements',
                        }
                    elif partial_failure:
                        incremental_recompute = {
                            'status': 'full_remesh_fallback',
                            'scope': 'compound_independent_components',
                            'reason': partial_failure,
                            'topology_requires_confirmation': True,
                        }
                except (OSError, ValueError, TypeError, json.JSONDecodeError, KeyError) as exc:
                    raise ValueError(f'增量复用清单无法验证：{exc}') from exc
            if mesh_json_path.is_file() and manifest_path.is_file() and msh_path.is_file():
                try:
                    cached_manifest = json.loads(manifest_path.read_text(encoding='utf8'))
                    cached_mesh = json.loads(mesh_json_path.read_text(encoding='utf8'))
                    cached_settings = cached_manifest.get('mesh') if isinstance(cached_manifest.get('mesh'), dict) else {}
                    if (cached_manifest.get('feature_revision') == graph.revision
                            and cached_mesh.get('feature_revision') == graph.revision
                            and float(cached_settings.get('size')) == mesh_size
                            and int(cached_settings.get('algorithm3d')) == algorithm3d
                            and int(cached_settings.get('element_order')) == element_order
                            and list(cached_settings.get('mesh_controls') or []) == list(graph.mesh_controls)):
                        volume_mesh = cached_mesh
                        cache_status = 'hit'
                except (OSError, ValueError, TypeError, json.JSONDecodeError):
                    volume_mesh = None
            try:
                if volume_mesh is None:
                    worker = Path(__file__).with_name('gmsh_worker.py')
                    env = {key: value for key, value in os.environ.items()
                           if key.upper() in {'PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA'}}
                    env['PYTHONIOENCODING'] = 'utf-8'
                    for blas_key in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS'):
                        env.setdefault(blas_key, '1')
                    request = {'graph': graph.as_dict(), 'mesh_size': mesh_size,
                               'algorithm3d': algorithm3d, 'element_order': element_order,
                               'optimize': optimize, 'project_root': str(root.resolve()),
                               'output_msh': str(msh_path.resolve()), 'output_mesh_json': str(mesh_json_path.resolve())}
                    process = subprocess.run(
                        [sys.executable, '-I', '-X', 'utf8', str(worker)],
                        input=json.dumps(request, ensure_ascii=False), text=True, encoding='utf8', errors='replace',
                        capture_output=True, timeout=180, cwd=root, env=env,
                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                    )
                    raw = [line for line in process.stdout.splitlines() if line.strip()]
                    payload = json.loads(raw[-1]) if raw else {}
                    if process.returncode != 0 or not payload.get('ok'):
                        raise ValueError(_format_gmsh_worker_error(payload, process.stderr))
                    volume_mesh = json.loads(mesh_json_path.read_text(encoding='utf8'))
            except (OSError, subprocess.SubprocessError, ValueError, KeyError, json.JSONDecodeError) as exc:
                if msh_path.exists():
                    msh_path.unlink()
                if mesh_json_path.exists():
                    mesh_json_path.unlink()
                raise ValueError(f'精确实体几何已生成，但 OpenCASCADE/Gmsh 体网格失败：{exc}') from exc
            mesh_summary = dict(mesh_summary, volume_nodes=len(volume_mesh.get('nodes', [])),
                                volume_elements=sum(len(block.get('elements', [])) for block in volume_mesh.get('element_blocks', [])),
                                element_types=[block.get('type') for block in volume_mesh.get('element_blocks', [])],
                                mesh_size=volume_mesh.get('mesh_size'), algorithm3d=volume_mesh.get('algorithm3d'),
                                element_order=volume_mesh.get('element_order'), quality=volume_mesh.get('quality'),
                                geometry_metrics=volume_mesh.get('geometry_metrics'),
                                feature_revision=volume_mesh.get('feature_revision'),
                                feature_entity_counts=volume_mesh.get('feature_entity_counts', {}),
                                abaqus_assembly=volume_mesh.get('abaqus_assembly', {'parts': [], 'instances': []}),
                                import_reports=volume_mesh.get('import_reports', []),
                                mesh_cache={'status': cache_status, 'key': cache_key},
                                incremental_recompute=incremental_recompute)
            topology_migration = _topology_migration_candidates(previous_mesh_for_migration, volume_mesh)
            if topology_migration is not None:
                mesh_summary['topology_migration'] = {
                    key: topology_migration.get(key)
                    for key in (
                        'schema_version', 'source_feature_revision', 'current_feature_revision',
                        'candidate_count', 'returned_candidate_count', 'matched_count',
                        'ambiguous_count', 'missing_count', 'candidates_truncated',
                        'candidate_entity_limit', 'candidate_limit',
                        'requires_agent_or_user_confirmation',
                    )
                }
            result['mesh'] = mesh_summary
            if incremental_recompute is not None:
                result['incremental_recompute'] = incremental_recompute
            if topology_migration is not None:
                result['topology_migration'] = topology_migration
            result['abaqus_regions'] = [
                {
                    'name': group.get('name'),
                    'dimension': group.get('dimension'),
                    'elset': group.get('abaqus_elset'),
                    'nset': group.get('abaqus_nset'),
                    'surface': group.get('abaqus_surface'),
                    'node_count': len(group.get('node_tags') or []),
                    'element_count': len(group.get('element_tags') or []),
                    'surface_face_count': group.get('surface_face_count', 0),
                    'material': group.get('material'),
                    'section': group.get('section'),
                    'role': group.get('role'),
                    'contact': group.get('contact'),
                }
                for group in volume_mesh.get('physical_groups', []) if isinstance(group, dict)
            ]
            result['abaqus_assembly'] = volume_mesh.get('abaqus_assembly', {'parts': [], 'instances': []})
            preview_deck = _render_abaqus_preview_deck(volume_mesh, title)
            # The renderer resolves revision-local Gmsh element tags to the
            # labels written into the Abaqus preview. Persist that mapping in
            # mesh.json so later deck edits can use stable feature ids.
            mesh_json_path.write_text(json.dumps(volume_mesh, ensure_ascii=False, indent=2), encoding='utf8')
            result['abaqus_feature_sets'] = volume_mesh.get('abaqus_feature_sets', {})
            part_asset_path = model_dir / f'{safe}.part.inp'
            part_asset_path.write_text(_render_abaqus_part_asset(volume_mesh, title), encoding='utf8')
            input_path = root / 'inputs' / f'{safe}.inp'
            mesh_input_path = model_dir / f'{safe}.mesh.inp'
            input_path.parent.mkdir(parents=True, exist_ok=True)
            input_path.write_text(preview_deck, encoding='utf8')
            mesh_input_path.write_text(preview_deck, encoding='utf8')
            mesh_manifest = _mesh_manifest(
                volume_mesh, graph, title,
                {'feature_graph': graph_path, 'mesh_json': mesh_json_path,
                 'mesh_msh': msh_path, 'part_asset': part_asset_path,
                 'mesh_input': mesh_input_path}, root,
            )
            if topology_migration is not None:
                mesh_manifest['topology_migration'] = topology_migration
            manifest_path.write_text(json.dumps(mesh_manifest, ensure_ascii=False, indent=2), encoding='utf8')
            client = self.compute_client()
            state = self.workflow()
            installation_id = (state.get('solver') or {}).get('id')
            if not installation_id:
                raise ValueError('当前没有选定的 Abaqus 安装，无法把实体网格登记到右侧')
            uploaded = client.upload_model({
                'schema_version': 'abaqus-deck/v1', 'title': title, 'deck': preview_deck,
                'assets': [], 'assumptions': ['这是几何预览输入，不含材料、截面、边界、载荷、分析步和输出请求。'],
                'purpose': 'geometry-preview',
            })
            validation = client.validate_model(uploaded['file_id'], installation_id)
            result['mesh_file'] = str(msh_path.relative_to(root)).replace('\\', '/')
            result['mesh_data_file'] = str(mesh_json_path.relative_to(root)).replace('\\', '/')
            result['mesh_asset_file'] = str(mesh_input_path.relative_to(root)).replace('\\', '/')
            result['part_asset_file'] = str(part_asset_path.relative_to(root)).replace('\\', '/')
            result['mesh_manifest_file'] = str(manifest_path.relative_to(root)).replace('\\', '/')
            # The complete audit manifest (including every migration entity)
            # stays on disk.  Return a compact Agent-facing copy so a large
            # CAD model does not force the model to parse a huge duplicated
            # payload; mesh_manifest_file remains the authoritative artifact.
            manifest_for_agent = dict(mesh_manifest)
            if topology_migration is not None:
                manifest_for_agent['topology_migration'] = mesh_summary.get('topology_migration')
                manifest_for_agent['details_in_mesh_data_file'] = True
            result['mesh_manifest'] = manifest_for_agent
            result['import_reports'] = volume_mesh.get('import_reports', [])
            result['mesh']['manifest_schema'] = mesh_manifest['schema_version']
            result['input_file'] = str(input_path.relative_to(root)).replace('\\', '/')
            result['validation_id'] = validation.get('validation_id')
            result['display'] = {'status': 'registered', 'validation_id': validation.get('validation_id'),
                                 'node_count': validation.get('node_count', 0), 'element_count': validation.get('element_count', 0)}
            result['geometry_preview'] = True
            result['summary'] += ' 已使用 OpenCASCADE/Gmsh 生成实体网格，并登记到右侧 Abaqus 几何预览。'
            result['next_step'] = '可将 part_asset_file 作为 geometry-only 的 *PART/*ASSEMBLY 骨架继续补全材料、截面、集合、接触、边界、分析步与输出；当前几何预览和骨架都被禁止直接提交。'
        else:
            result['next_step'] = '当前有限元适配器暂未接通该特征图的体网格登记；请保留特征图和 OBJ，后续映射必须生成该求解器的完整输入文件，不能用包围盒替代。'
        return result

    def edit_cad_feature_graph(self, args):
        root = shared._project_root()
        relative = str(args.get('filename') or '').replace('\\', '/')
        source = contained(root, relative if relative.startswith('models/') else f'models/{relative}')
        if source.parent != (root / 'models').resolve() or source.suffix.lower() != '.json' or not source.name.endswith('.feature.json'):
            raise ValueError('只能编辑当前项目 models/ 下的 .feature.json 特征源')
        if not source.is_file():
            raise ValueError(f'特征源不存在：{relative}')
        try:
            payload = json.loads(source.read_text(encoding='utf8'))
            graph = normalize_feature_graph(payload)
        except (OSError, json.JSONDecodeError, FeatureGraphError) as exc:
            raise ValueError(f'特征源无法读取：{exc}') from exc
        model = graph.as_dict()
        nodes = model['features']
        by_id = {str(item['id']): item for item in nodes}
        for operation in args['operations']:
            if not isinstance(operation, dict):
                raise ValueError('每个特征编辑操作必须是对象')
            action = str(operation.get('action') or '').strip().lower()
            feature_id = str(operation.get('feature_id') or '').strip()
            if action == 'add_feature':
                feature = operation.get('feature')
                if not isinstance(feature, dict) or not feature.get('id'):
                    raise ValueError('add_feature 需要包含 id 的 feature 对象')
                new_id = str(feature['id'])
                if new_id in by_id:
                    raise ValueError(f'特征 {new_id} 已存在，不能重复添加')
                nodes.append(dict(feature))
                by_id[new_id] = nodes[-1]
                continue
            if not feature_id:
                raise ValueError(f'{action} 必须提供 feature_id')
            if feature_id not in by_id:
                raise ValueError(f'没有找到特征 {feature_id}')
            if action == 'replace_parameters':
                parameters = operation.get('parameters')
                if not isinstance(parameters, dict):
                    raise ValueError('replace_parameters 需要 parameters 对象')
                by_id[feature_id]['parameters'] = parameters
            elif action == 'replace_feature':
                feature = operation.get('feature')
                if not isinstance(feature, dict) or str(feature.get('id') or '') != feature_id:
                    raise ValueError('replace_feature 的 feature.id 必须与 feature_id 一致')
                index = next(index for index, item in enumerate(nodes) if str(item.get('id')) == feature_id)
                nodes[index] = dict(feature)
                by_id[feature_id] = nodes[index]
            elif action == 'remove_feature':
                dependents = [str(item.get('id')) for item in nodes
                              if feature_id in list(item.get('inputs') or []) or item.get('input') == feature_id]
                if dependents:
                    raise ValueError(f'特征 {feature_id} 仍被 {", ".join(dependents)} 引用，请先修改依赖')
                nodes[:] = [item for item in nodes if str(item.get('id')) != feature_id]
                by_id.pop(feature_id, None)
                if model.get('result') == feature_id:
                    raise ValueError('不能删除当前 result 特征，请先把 result 改到新的实体')
            else:
                raise ValueError(f'不支持的特征编辑操作：{action}')
        try:
            edited = normalize_feature_graph(model)
        except FeatureGraphError as exc:
            raise ValueError(f'特征编辑后校验失败：{exc}') from exc
        manifest_source = source.with_name(source.name.replace('.feature.json', '.mesh.manifest.json'))
        mesh_manifest = None
        if manifest_source.is_file():
            try:
                mesh_manifest = json.loads(manifest_source.read_text(encoding='utf8'))
            except (OSError, json.JSONDecodeError):
                mesh_manifest = None
        impact = _feature_mesh_change_impact(edited, mesh_manifest)
        title = str(payload.get('title') or source.stem.replace('.feature', '')).strip()
        source.write_text(json.dumps({**edited.as_dict(), 'title': title}, ensure_ascii=False, indent=2), encoding='utf8')
        return dict(ok=True, summary='参数化特征图已创建新的修订；旧网格和拓扑引用已标记为待重建。',
                    feature_file=str(source.relative_to(root)).replace('\\', '/'), feature_revision=edited.revision,
                    model=edited.as_dict(), change_impact=impact,
                    mesh_manifest_file=(str(manifest_source.relative_to(root)).replace('\\', '/') if manifest_source.is_file() else None),
                    next_step='必须把返回的 model 传给 create_cad_feature_graph 重新生成精确网格；在此之前不能使用旧 mesh_asset 或旧拓扑集合。')

    def load_cad_feature_graph(self, args):
        root = shared._project_root()
        relative = str(args.get('filename') or '').replace('\\', '/')
        source = contained(root, relative if relative.startswith('models/') else f'models/{relative}')
        if source.parent != (root / 'models').resolve() or source.suffix.lower() != '.json' or not source.name.endswith('.feature.json'):
            raise ValueError('只能读取当前项目 models/ 下的 .feature.json 特征源')
        if not source.is_file():
            raise ValueError(f'特征源不存在：{relative}')
        try:
            payload = json.loads(source.read_text(encoding='utf8'))
            graph = normalize_feature_graph(payload)
        except (OSError, json.JSONDecodeError, FeatureGraphError) as exc:
            raise ValueError(f'特征源无法复载：{exc}') from exc
        mesh_source = source.with_name(source.name.replace('.feature.json', '.mesh.json'))
        part_asset_source = source.with_name(source.name.replace('.feature.json', '.part.inp'))
        manifest_source = source.with_name(source.name.replace('.feature.json', '.mesh.manifest.json'))
        mesh_info = None
        if mesh_source.is_file():
            try:
                mesh_payload = json.loads(mesh_source.read_text(encoding='utf8'))
                mesh_info = {
                    'feature_revision': mesh_payload.get('feature_revision'),
                    'stale': mesh_payload.get('feature_revision') not in (None, graph.revision),
                    'feature_entity_counts': mesh_payload.get('feature_entity_counts', {}),
                    'feature_entities': mesh_payload.get('feature_entities', {}),
                    'feature_element_tags': mesh_payload.get('feature_element_tags', {}),
                    'abaqus_feature_sets': mesh_payload.get('abaqus_feature_sets', {}),
                    'abaqus_assembly': mesh_payload.get('abaqus_assembly', {'parts': [], 'instances': []}),
                    'geometry_metrics': mesh_payload.get('geometry_metrics'),
                    'quality': mesh_payload.get('quality'),
                    'mesh_size': mesh_payload.get('mesh_size'),
                    'element_order': mesh_payload.get('element_order'),
                    'units': mesh_payload.get('units'),
                    'import_reports': mesh_payload.get('import_reports', []),
                }
                if part_asset_source.is_file():
                    mesh_info['part_asset_file'] = str(part_asset_source.relative_to(root)).replace('\\', '/')
                if manifest_source.is_file():
                    mesh_info['mesh_manifest_file'] = str(manifest_source.relative_to(root)).replace('\\', '/')
                    try:
                        mesh_manifest = json.loads(manifest_source.read_text(encoding='utf8'))
                        mesh_info['mesh_manifest'] = mesh_manifest
                        if isinstance(mesh_manifest.get('topology_migration'), dict):
                            mesh_info['topology_migration'] = mesh_manifest['topology_migration']
                        impact = _feature_mesh_change_impact(graph, mesh_manifest)
                        if impact is not None:
                            mesh_info['change_impact'] = impact
                            mesh_info['stale'] = bool(impact['stale'])
                    except (OSError, json.JSONDecodeError):
                        mesh_info['mesh_manifest_status'] = 'unreadable'
            except (OSError, json.JSONDecodeError):
                mesh_info = {'status': 'unreadable', 'path': str(mesh_source.relative_to(root)).replace('\\', '/')}
        return dict(ok=True, summary=f'已复载参数化几何“{payload.get("title") or source.stem}”，可以继续编辑或重新生成预览。',
                    feature_file=str(source.relative_to(root)).replace('\\', '/'), feature_revision=graph.revision,
                    model=graph.as_dict(), title=payload.get('title') or source.stem,
                    features=[{'id': node.id, 'kind': node.kind, 'inputs': list(node.inputs)} for node in graph.features],
                    named_regions=list(graph.named_regions), mesh_info=mesh_info)

    def select_cad_topology(self, args):
        root = shared._project_root()
        relative = str(args.get('filename') or '').replace('\\', '/')
        if relative.endswith('.feature.json'):
            relative = relative[:-len('.feature.json')] + '.mesh.json'
        source = contained(root, relative if relative.startswith('models/') else f'models/{relative}')
        if source.parent != (root / 'models').resolve() or source.suffix.lower() != '.json' or not source.name.endswith('.mesh.json'):
            raise ValueError('只能读取当前项目 models/ 下的 .mesh.json 或对应 .feature.json')
        if not source.is_file():
            raise ValueError(f'网格拓扑文件不存在：{relative}')
        try:
            payload = json.loads(source.read_text(encoding='utf8'))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f'网格拓扑文件无法读取：{exc}') from exc
        revision = payload.get('feature_revision')
        expected = args.get('expected_revision')
        if expected is not None and expected != revision:
            return dict(ok=True, status='stale', stale=True, feature_revision=revision,
                        expected_revision=expected, matches=[],
                        summary='几何已经重算，旧拓扑引用已失效；请先重新读取当前 mesh.json。')
        dimension = args.get('dimension')
        feature_id = args.get('feature_id')
        topology_key = args.get('topology_key')
        geometry_type = args.get('geometry_type')
        adjacent_geometry_type = args.get('adjacent_geometry_type')
        adjacent_relation = args.get('adjacent_relation')
        boundary_role = args.get('boundary_role')
        requested_normal = args.get('normal')
        normal_tolerance = float(args.get('normal_tolerance', 0.02))
        if topology_key is not None and (not isinstance(topology_key, str) or not topology_key.strip()):
            raise ValueError('拓扑筛选 topology_key 必须是非空字符串')
        if geometry_type is not None and (not isinstance(geometry_type, str) or not geometry_type.strip()):
            raise ValueError('拓扑筛选 geometry_type 必须是非空字符串')
        if adjacent_geometry_type is not None and (not isinstance(adjacent_geometry_type, str) or not adjacent_geometry_type.strip()):
            raise ValueError('拓扑筛选 adjacent_geometry_type 必须是非空字符串')
        if adjacent_relation is not None and (not isinstance(adjacent_relation, str) or adjacent_relation.strip().lower() not in {'upward', 'downward'}):
            raise ValueError('拓扑筛选 adjacent_relation 只能是 upward 或 downward')
        if boundary_role is not None and (not isinstance(boundary_role, str) or boundary_role.strip().lower() not in {
            'outer', 'inner', 'mixed', 'boundary', 'unknown', 'solid'
        }):
            raise ValueError('拓扑筛选 boundary_role 只能是 outer、inner、mixed、boundary、unknown 或 solid')
        if requested_normal is not None:
            if not isinstance(requested_normal, list) or len(requested_normal) != 3:
                raise ValueError('拓扑筛选 normal 必须包含 3 个数值')
            length = math.sqrt(sum(float(value) * float(value) for value in requested_normal))
            if length <= 1e-12 or not math.isfinite(length):
                raise ValueError('拓扑筛选 normal 不能是零向量')
            requested_normal = [float(value) / length for value in requested_normal]
            if normal_tolerance < 0 or normal_tolerance > 1:
                raise ValueError('拓扑筛选 normal_tolerance 必须在 0 到 1 之间')
        axis = args.get('axis')
        side = args.get('side')
        value = args.get('value')
        tolerance = float(args.get('tolerance', 1e-8))
        if side is not None and side not in {'min', 'max'}:
            raise ValueError('拓扑筛选 side 必须是 min 或 max')
        if axis is not None and value is None and side is None:
            raise ValueError('拓扑筛选指定 axis 时必须同时提供 value 或 side')
        if side is not None and axis is None:
            raise ValueError('拓扑筛选指定 side 时必须同时提供 axis')
        if axis is not None and not 0 <= int(axis) <= 2:
            raise ValueError('拓扑筛选 axis 必须是 0、1 或 2')
        requested_bbox = args.get('bbox')
        if requested_bbox is not None and (not isinstance(requested_bbox, list) or len(requested_bbox) != 6):
            raise ValueError('拓扑筛选 bbox 必须包含 6 个数值')
        # A semantic side selection is evaluated against the current revision's
        # entity centers, so callers never have to guess a transient OCC tag or
        # a rounded coordinate plane.  Restrict the candidate set first so
        # feature-local min/max selection remains deterministic.
        side_target = None
        if side is not None:
            side_axis = int(axis)
            centers = []
            for current_feature, entities in (payload.get('feature_entities') or {}).items():
                if feature_id and current_feature != feature_id:
                    continue
                for entity in entities if isinstance(entities, list) else []:
                    if not isinstance(entity, dict):
                        continue
                    if dimension is not None and int(entity.get('dimension', 0)) != int(dimension):
                        continue
                    if geometry_type is not None and str(entity.get('geometry_type') or '').lower() != str(geometry_type).strip().lower():
                        continue
                    if adjacent_geometry_type is not None:
                        adjacent = entity.get('adjacent_semantics') if isinstance(entity.get('adjacent_semantics'), list) else []
                        if not any(str(item.get('geometry_type') or '').lower() == str(adjacent_geometry_type).strip().lower()
                                   and (adjacent_relation is None or str(item.get('relation') or '').lower() == adjacent_relation.strip().lower())
                                   for item in adjacent if isinstance(item, dict)):
                            continue
                    elif adjacent_relation is not None:
                        adjacent = entity.get('adjacent_semantics') if isinstance(entity.get('adjacent_semantics'), list) else []
                        if not any(str(item.get('relation') or '').lower() == adjacent_relation.strip().lower()
                                   for item in adjacent if isinstance(item, dict)):
                            continue
                    if boundary_role is not None:
                        actual_role = str(entity.get('boundary_role') or 'unknown').lower()
                        if boundary_role.strip().lower() == 'boundary':
                            if actual_role not in {'outer', 'inner', 'mixed'}:
                                continue
                        elif actual_role != boundary_role.strip().lower():
                            continue
                    if requested_normal is not None:
                        actual_normal = entity.get('normal')
                        if not isinstance(actual_normal, list) or len(actual_normal) < 3:
                            continue
                        if sum(float(actual_normal[index]) * requested_normal[index] for index in range(3)) < 1.0 - normal_tolerance:
                            continue
                    entity_bbox = entity.get('bbox')
                    if isinstance(entity_bbox, list) and len(entity_bbox) == 6:
                        centers.append((float(entity_bbox[side_axis]) + float(entity_bbox[side_axis + 3])) / 2.0)
            if centers:
                side_target = min(centers) if side == 'min' else max(centers)
        matches = []
        for current_feature, entities in (payload.get('feature_entities') or {}).items():
            if feature_id and current_feature != feature_id:
                continue
            for entity in entities if isinstance(entities, list) else []:
                if not isinstance(entity, dict):
                    continue
                current_dimension = int(entity.get('dimension', 0))
                current_bbox = entity.get('bbox')
                if dimension is not None and current_dimension != int(dimension):
                    continue
                if topology_key is not None and entity.get('topology_key') != topology_key:
                    continue
                if geometry_type is not None and str(entity.get('geometry_type') or '').lower() != str(geometry_type).strip().lower():
                    continue
                if adjacent_geometry_type is not None:
                    adjacent = entity.get('adjacent_semantics') if isinstance(entity.get('adjacent_semantics'), list) else []
                    if not any(str(item.get('geometry_type') or '').lower() == str(adjacent_geometry_type).strip().lower()
                               and (adjacent_relation is None or str(item.get('relation') or '').lower() == adjacent_relation.strip().lower())
                               for item in adjacent if isinstance(item, dict)):
                        continue
                elif adjacent_relation is not None:
                    adjacent = entity.get('adjacent_semantics') if isinstance(entity.get('adjacent_semantics'), list) else []
                    if not any(str(item.get('relation') or '').lower() == adjacent_relation.strip().lower()
                               for item in adjacent if isinstance(item, dict)):
                        continue
                if boundary_role is not None:
                    actual_role = str(entity.get('boundary_role') or 'unknown').lower()
                    if boundary_role.strip().lower() == 'boundary':
                        if actual_role not in {'outer', 'inner', 'mixed'}:
                            continue
                    elif actual_role != boundary_role.strip().lower():
                        continue
                if requested_normal is not None:
                    actual_normal = entity.get('normal')
                    if not isinstance(actual_normal, list) or len(actual_normal) < 3:
                        continue
                    if sum(float(actual_normal[index]) * requested_normal[index] for index in range(3)) < 1.0 - normal_tolerance:
                        continue
                if not isinstance(current_bbox, list) or len(current_bbox) != 6:
                    continue
                current_bbox = [float(item) for item in current_bbox]
                if axis is not None:
                    coordinate = int(axis)
                    if side_target is not None:
                        center = (current_bbox[coordinate] + current_bbox[coordinate + 3]) / 2.0
                        if abs(center - side_target) > tolerance:
                            continue
                    elif value is not None:
                        if abs(current_bbox[coordinate] - float(value)) > tolerance and abs(current_bbox[coordinate + 3] - float(value)) > tolerance:
                            continue
                if requested_bbox is not None:
                    if any(current_bbox[index + 3] < float(requested_bbox[index]) - tolerance or
                           current_bbox[index] > float(requested_bbox[index + 3]) + tolerance for index in range(3)):
                        continue
                center = entity.get('center')
                if not isinstance(center, list) or len(center) != 3:
                    center = [(current_bbox[index] + current_bbox[index + 3]) / 2.0 for index in range(3)]
                item = {'feature_id': current_feature, 'dimension': current_dimension,
                        'entity_type': entity.get('entity_type') or {0: 'vertex', 1: 'edge', 2: 'face', 3: 'body'}.get(current_dimension, 'entity'),
                        'geometry_type': entity.get('geometry_type'),
                        'feature_kind': entity.get('feature_kind'),
                        'source_features': entity.get('source_features') or [],
                        'boundary_role': entity.get('boundary_role') or 'unknown',
                        'tag': int(entity.get('tag')), 'bbox': current_bbox,
                        'center': [float(value) for value in center],
                        'topology_key': entity.get('topology_key'),
                        'semantic_key': entity.get('semantic_key') or entity.get('topology_key'),
                        'adjacent_entities': entity.get('adjacent_entities') or {'upward': [], 'downward': []},
                        'adjacent_semantics': entity.get('adjacent_semantics') or []}
                if isinstance(entity.get('normal'), list) and len(entity['normal']) >= 3:
                    item['normal'] = [float(value) for value in entity['normal'][:3]]
                feature_set = (payload.get('abaqus_feature_sets') or {}).get(current_feature)
                if isinstance(feature_set, dict) and feature_set.get('name'):
                    item['abaqus_elset'] = feature_set['name']
                matches.append(item)
        return dict(ok=True, status='matched', stale=False, feature_revision=revision,
                    matches=matches, count=len(matches),
                    summary=f'当前修订匹配到 {len(matches)} 个几何实体。')
