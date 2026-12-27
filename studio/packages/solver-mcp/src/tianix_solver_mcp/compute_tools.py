"""Native solver orchestration through public HTTP, with Studio decision gates."""
import json
import base64
import binascii
import hashlib
import os
import re
import time
from pathlib import Path
from tianix_solver_sdk.compute import ComputeClient
from tianix_solver_sdk.workspace import atomic_json, contained
from . import server as shared

MODEL_SCHEMA = {'type':'object','required':['schema_version','units','analysis','mesh','material','constraints','loads','assumptions'],
 'properties':{
  'schema_version':{'const':'fem-solid/v1'},'units':{'const':'SI'},'analysis':{'const':'linear_static'},
  'mesh':{'type':'object','description':'box: {type:"box",size:[Lx,Ly,Lz],origin:[0,0,0],divisions:[nx,ny,nz]}，每方向1至100，最多100000节点；显式真实网格: {type:"explicit",nodes:[[x,y,z],...],elements:[[从0开始的节点索引],...],cell_type:"hex8"或"tet4"}，最多100000节点、150000单元。'},
  'material':{'type':'object','required':['E','nu'],'properties':{'E':{'type':'number','exclusiveMinimum':0},'nu':{'type':'number','exclusiveMinimum':-1,'exclusiveMaximum':.5}}},
  'constraints':{'type':'array','minItems':1,'items':{'type':'object'},'description':'每项 {axis:0/1/2,value:平面坐标,components:[0,1,2]} 或 {nodes:[节点索引],components:[方向]}，表示零位移约束。'},
  'loads':{'type':'array','minItems':1,'items':{'type':'object'},'description':'每项 {axis:0/1/2,value:平面坐标,force:[Fx,Fy,Fz]} 或 {nodes:[索引],force:[Fx,Fy,Fz]}，force 是该选区总合力N，按节点均分。'},
  'assumptions':{'type':'array','items':{'type':'string'}}},'additionalProperties':False}

EXTERNAL_ASSET_THRESHOLD = 8 * 1024 * 1024

COMPUTE_TOOLS=[
 ('get_solver_capabilities','读取所选求解器的精确身份、完整能力、参数规则入口和实际限制。几何与离散工具独立于求解服务。',{'type':'object','properties':{},'additionalProperties':False}),
 ('inspect_cad_semantics','读取既有models/*.mesh.inp及其manifest的命名区域、NSET/ELSET/SURFACE、材料/接触/耦合候选与PART/INSTANCE映射。返回语义及版本/摘要校验，不修改输入。',{'type':'object','properties':{'mesh_asset':{'type':'string','description':'既有models/下.mesh.inp资产路径及对应manifest。'}},'required':['mesh_asset'],'additionalProperties':False}),
 ('create_abaqus_input','生成并校验完整Abaqus .inp；保留任意关键字、数据块、注释、INCLUDE及用户子程序，由本机Abaqus判定语义。不自动提交，失败保留草稿和报告。可选mesh_asset引用既有models/*.mesh.inp及对应manifest，校验revision与SHA；需要拓扑重绑定时使用semantic_bindings。assets/asset_refs提供INCLUDE闭包，mesh_asset_file为实际INCLUDE文件名；user_subroutine为相对路径并传给Abaqus user=。',{'type':'object','properties':{'deck':{'type':'string','minLength':1,'description':'完整 Abaqus .inp 文本，支持任意关键字和数据块。'},'assets':{'type':'array','description':'可被 *INCLUDE、用户子程序或数据选项引用的项目内辅助输入文件。路径必须是相对于 model.inp 的安全路径；文本文件使用 content，二进制或非 UTF-8 文件使用严格 Base64 的 content_base64。','items':{'type':'object','required':['path'],'additionalProperties':False,'oneOf':[{'required':['content']},{'required':['content_base64']}],'properties':{'path':{'type':'string'},'content':{'type':'string'},'content_base64':{'type':'string'}}}},'asset_refs':{'type':'array','description':'当前项目内已有文件的引用，适合大型网格/表格。每项为 {source:"models/网格.inp",path:"网格.inp"}；服务只读并在校验快照中递归复制。','items':{'oneOf':[{'type':'string'},{'type':'object','required':['source'],'additionalProperties':False,'properties':{'source':{'type':'string'},'path':{'type':'string'}}}]}},'mesh_asset':{'type':'string','description':'既有models/下.mesh.inp及对应manifest；校验当前来源revision与资产SHA。'},'semantic_bindings':{'type':'array','description':'Optional explicit CAD semantic binding. Each item contains region and abaqus_name, with optional instance for an assembly-qualified reference. The service verifies the generated set and its reference in the full deck.'},'user_subroutine':{'type':'string','description':'assets 或 asset_refs 中用户子程序源文件的相对路径，例如 subroutines/material.for；提交时传给 Abaqus user=。'},'filename':{'type':'string','maxLength':120,'description':'当前项目 inputs/ 下保存的文件名，默认 model.inp。'},'title':{'type':'string','maxLength':160,'description':'面向用户的模型名称。'},'assumptions':{'type':'array','items':{'type':'string'}}},'required':['deck'],'additionalProperties':False}),
 ('create_fem_model','兼容fem-solid/v1/MAPDL typed输入：小变形线弹性静力、hex8/tet4、零位移约束和节点总合力。完整Abaqus关键字输入由create_abaqus_input提供。',{'type':'object','properties':{'model':MODEL_SCHEMA},'required':['model'],'additionalProperties':False}),
 ('check_abaqus_input','用本机已配置Abaqus对指定或当前完整.inp执行数据检查，不进入正式求解。返回实际检查状态、错误片段/行号/分类与reports/诊断文件；在隔离副本运行，原输入保留。',{'type':'object','properties':{'validation_id':{'type':'string','description':'可选；省略时检查当前会话最近一次 Abaqus 输入。'}},'additionalProperties':False}),
 ('inspect_abaqus_input','读取指定或当前Abaqus输入的关键字顺序、作用范围、行号及Part/Assembly/Instance、集合、Surface、Material、Step、Contact语义摘要。',{'type':'object','properties':{'validation_id':{'type':'string','description':'可选；省略时读取当前会话最近一次 Abaqus 输入。'}},'additionalProperties':False}),
    ('edit_abaqus_input','局部编辑当前Abaqus输入并保存新的不可变版本。支持replace/remove/insert_before/insert_after/append；未命中块保留。返回前后SHA、结构化diff、受影响语义和新validation；已有CAD来源与绑定随新deck更新。',{'type':'object','properties':{'validation_id':{'type':'string'},'title':{'type':'string','maxLength':160},'operations':{'type':'array','minItems':1,'items':{'type':'object','description':'例如 {action:"replace", keyword:"STATIC", occurrence:0, text:"*STATIC\\n0.01, 1.0"}。'} }},'required':['operations'],'additionalProperties':False}),
 ('cancel_job','请求取消当前对话的计算任务，返回实际取消状态。',{'type':'object','properties':{},'additionalProperties':False}),
]

class ComputeTools:
    def compute_client(self):
        client=ComputeClient(os.environ['SOLVER_API_URL'],os.environ['SOLVER_API_KEY'])
        client.register_workspace(shared._project_root())
        return client

    def _load_cad_manifest(self, root: Path, mesh_asset: str, *, require_schema: bool = True):
        """Load the exact CAD-to-solver manifest for a generated mesh asset."""
        if not isinstance(mesh_asset, str) or not mesh_asset.strip():
            raise ValueError('mesh_asset需要带受支持manifest的.mesh.inp路径')
        source = contained(root, mesh_asset)
        models = (root / 'models').resolve()
        if source.parent != models or not source.name.endswith('.mesh.inp') or not source.is_file():
            raise ValueError('mesh_asset 必须是当前项目 models/ 下已经生成的 .mesh.inp 网格资产')
        manifest_path = source.with_name(source.name[:-len('.mesh.inp')] + '.mesh.manifest.json')
        if not manifest_path.is_file():
            raise ValueError(f'网格资产缺少语义清单：{manifest_path.name}；请先重新生成几何网格')
        try:
            manifest = json.loads(manifest_path.read_text(encoding='utf8'))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f'无法读取网格语义清单：{manifest_path.name}') from exc
        if not isinstance(manifest, dict):
            raise ValueError(f'网格语义清单版本不受支持：{manifest_path.name}')
        if require_schema and manifest.get('schema_version') != 'particraft-mesh-manifest/v1':
            raise ValueError(f'网格语义清单版本不受支持：{manifest_path.name}')
        return source, manifest_path, manifest

    @staticmethod
    def _validate_cad_mesh_asset(root: Path, source: Path, manifest: dict):
        """Reject a mesh whose source revision or persisted bytes no longer match.

        A feature graph is deliberately editable in place.  Without this check an
        Agent can accidentally combine a new ``.feature.json`` with an old
        ``.mesh.inp`` and still produce a syntactically valid deck that points at
        stale topology.  User-created manifests from older versions may not have
        asset digests, so the stronger checks are applied when the manifest carries
        the corresponding evidence.
        """
        if not isinstance(manifest, dict):
            return
        declared_revision = manifest.get('feature_revision')
        assets = manifest.get('assets') if isinstance(manifest.get('assets'), dict) else {}
        mesh_digest = None
        feature_digest = None
        feature_path = None
        for item in assets.values():
            if not isinstance(item, dict):
                continue
            path = str(item.get('path') or '').replace('\\', '/')
            if path == str(source.relative_to(root)).replace('\\', '/'):
                mesh_digest = item
            if path.endswith('.feature.json'):
                feature_digest = item
                feature_path = path
        if mesh_digest and mesh_digest.get('sha256'):
            actual = hashlib.sha256(source.read_bytes()).hexdigest()
            if actual != mesh_digest.get('sha256'):
                raise ValueError(
                    f'网格资产 {source.name} 的内容哈希与语义清单不一致，'
                    '可能是旧网格或文件被替换；请重新调用 create_cad_feature_graph 生成当前网格。'
                )
        if not feature_path:
            return
        feature_source = (root / feature_path).resolve()
        if not feature_source.is_relative_to(root.resolve()) or not feature_source.is_file():
            raise ValueError(
                f'网格语义清单引用的特征源不存在：{feature_path}；'
                '请先重新生成当前特征图和网格。'
            )
        try:
            feature_payload = json.loads(feature_source.read_text(encoding='utf8'))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f'网格语义清单引用的特征源无法读取：{feature_path}') from exc
        current_revision = feature_payload.get('revision')
        if declared_revision and current_revision and str(declared_revision) != str(current_revision):
            raise ValueError(
                f'网格资产 {source.name} 属于特征修订 {declared_revision}，'
                f'当前特征图已是 {current_revision}；旧拓扑和集合不能继续使用。'
                '网格来源revision与当前模型不一致。'
            )
        if feature_digest and feature_digest.get('sha256'):
            actual = hashlib.sha256(feature_source.read_bytes()).hexdigest()
            if actual != feature_digest.get('sha256'):
                raise ValueError(
                    f'特征源 {feature_path} 的内容哈希与网格语义清单不一致；'
                    '请重新生成当前特征图和网格，避免沿用旧拓扑。'
                )

    @staticmethod
    def _validate_mesh_include(deck: str, asset_name: str):
        """Ensure an explicitly attached mesh is actually included by the deck."""
        expected = Path(str(asset_name).replace('\\', '/')).name.lower()
        include_pattern = re.compile(
            r'(?im)^\s*\*include\b[^\r\n]*\binput\s*=\s*'
            r'(?:"([^"]+)"|\'([^\']+)\'|([^,\s]+))'
        )
        found = []
        for match in include_pattern.finditer(str(deck or '')):
            value = next((item for item in match.groups() if item is not None), '')
            normalized = value.strip().strip('<>').replace('\\', '/').lower()
            found.append(normalized)
            if Path(normalized).name == expected:
                return
        raise ValueError(
            f'\u5df2\u9644\u52a0\u7f51\u683c\u8d44\u4ea7 {asset_name}\uff0c\u4f46 deck \u6ca1\u6709\u7528 '
            f'*INCLUDE, INPUT={asset_name} \u5f15\u7528\u5b83\uff1b'
            f'\u5f53\u524d\u68c0\u6d4b\u5230\u7684 INCLUDE\uff1a{", ".join(found) or "\u65e0"}\u3002'
            '\u8bf7\u4f7f\u7528\u8fd4\u56de\u7684 mesh_asset_file \u6587\u4ef6\u540d\uff0c'
            '\u4e0d\u80fd\u81ea\u884c\u6539\u540d\u6216\u7701\u7565\u7f51\u683c\u3002'
        )

    @staticmethod
    def _cad_manifest_integrity(manifest: dict):
        """Check cross-object consistency before exposing CAD solver mappings."""
        if not isinstance(manifest, dict):
            raise ValueError('网格语义清单必须是对象')
        region_signatures = manifest.get('named_region_signatures')
        region_names = {
            str(name) for name in region_signatures
        } if isinstance(region_signatures, dict) else set()
        groups = manifest.get('physical_groups')
        groups = groups if isinstance(groups, list) else []
        errors = []
        warnings = []
        group_names = set()
        solver_names = {}
        for index, group in enumerate(groups):
            if not isinstance(group, dict):
                errors.append(f'physical_groups[{index}] 不是对象')
                continue
            group_name = str(group.get('name') or '').strip()
            if not group_name:
                errors.append(f'physical_groups[{index}] 缺少 name')
                continue
            if group_name in group_names:
                errors.append(f'physical_groups 重复区域名：{group_name}')
            group_names.add(group_name)
            for key in ('abaqus_elset', 'abaqus_nset', 'abaqus_surface'):
                value = str(group.get(key) or '').strip()
                if not value:
                    continue
                previous = solver_names.get(value)
                if previous and previous != group_name:
                    errors.append(f'Abaqus 集合名 {value} 同时属于 {previous} 和 {group_name}')
                solver_names[value] = group_name
        if region_names:
            missing_groups = sorted(region_names - group_names)
            extra_groups = sorted(group_names - region_names)
            if missing_groups:
                warnings.append(f'命名区域没有 physical_group：{", ".join(missing_groups)}')
            if extra_groups:
                warnings.append(f'physical_group 没有命名区域定义：{", ".join(extra_groups)}')
        assembly = manifest.get('assembly') if isinstance(manifest.get('assembly'), dict) else {}
        parts = assembly.get('parts') if isinstance(assembly.get('parts'), list) else []
        instances = assembly.get('instances') if isinstance(assembly.get('instances'), list) else []
        part_names = {
            str(item.get('name'))
            for item in parts if isinstance(item, dict) and item.get('name')
        }
        instance_names = set()
        for index, instance in enumerate(instances):
            if not isinstance(instance, dict):
                errors.append(f'assembly.instances[{index}] 不是对象')
                continue
            instance_name = str(instance.get('name') or '').strip()
            part_name = str(instance.get('part') or '').strip()
            if not instance_name or not part_name:
                errors.append(f'assembly.instances[{index}] 缺少 name 或 part')
                continue
            if instance_name in instance_names:
                errors.append(f'assembly.instances 重复名称：{instance_name}')
            instance_names.add(instance_name)
            if part_names and part_name not in part_names:
                errors.append(f'实例 {instance_name} 引用了不存在的 PART：{part_name}')
        if errors:
            raise ValueError('网格语义清单结构无效：' + '；'.join(errors))
        return {
            'status': 'warning' if warnings else 'valid',
            'warnings': warnings,
            'region_count': len(region_names),
            'physical_group_count': len(groups),
            'part_count': len(part_names),
            'instance_count': len(instance_names),
        }

    @staticmethod
    def _compact_cad_semantics(mesh_asset: str, manifest: dict):
        """Return actionable mappings without copying large node/element tables."""
        raw_regions = manifest.get('named_region_signatures')
        raw_groups = manifest.get('physical_groups')
        groups = {
            str(item.get('name')): item for item in (raw_groups if isinstance(raw_groups, list) else [])
            if isinstance(item, dict) and item.get('name')
        }
        regions = []
        for value in (raw_regions.values() if isinstance(raw_regions, dict) else []):
            if not isinstance(value, dict):
                continue
            name = str(value.get('name') or '')
            group = groups.get(name, {})
            regions.append({
                'name': name, 'feature': value.get('feature'), 'entity': value.get('entity'),
                'role': value.get('role'), 'where': value.get('where') or {},
                'material': value.get('material'), 'section': value.get('section'),
                'contact': value.get('contact'), 'coupling': value.get('coupling'),
                'coupling_role': value.get('coupling_role'),
                'abaqus_elset': group.get('abaqus_elset'), 'abaqus_nset': group.get('abaqus_nset'),
                'abaqus_surface': group.get('abaqus_surface'),
                'element_count': int(group.get('element_count') or 0),
                'node_count': int(group.get('node_count') or 0),
                'surface_face_count': int(group.get('surface_face_count') or 0),
            })
        regions.sort(key=lambda item: item['name'])
        raw_features = manifest.get('feature_sets')
        feature_sets = []
        if isinstance(raw_features, dict):
            for feature_id, value in raw_features.items():
                if not isinstance(value, dict):
                    continue
                labels = value.get('element_labels') if isinstance(value.get('element_labels'), list) else []
                feature_sets.append({
                    'feature': str(feature_id), 'name': value.get('name'),
                    'element_count': len(labels),
                    'first_element': labels[0] if labels else None,
                    'last_element': labels[-1] if labels else None,
                })
        feature_sets.sort(key=lambda item: item['feature'])
        candidates = manifest.get('semantic_candidates')
        candidates = candidates if isinstance(candidates, dict) else {}
        assembly = manifest.get('assembly')
        assembly = assembly if isinstance(assembly, dict) else {}
        parts = [
            {key: value for key, value in item.items() if key in {'name', 'source_feature', 'source_chain'}}
            for item in assembly.get('parts', []) if isinstance(item, dict)
        ]
        instances = [
            {key: value for key, value in item.items()
             if key in {'id', 'name', 'part', 'source_feature', 'label', 'matrix', 'frame'}}
            for item in assembly.get('instances', []) if isinstance(item, dict)
        ]
        asset_manifest = manifest.get('assets', {}).get('manifest') if isinstance(manifest.get('assets'), dict) else None
        return {
            'schema_version': 'particraft-cad-semantics/v1', 'mesh_asset': mesh_asset,
            'mesh_manifest_file': asset_manifest.get('path') if isinstance(asset_manifest, dict) else None,
            'title': manifest.get('title'), 'units': manifest.get('units'),
            'feature_revision': manifest.get('feature_revision'), 'result_feature': manifest.get('result_feature'),
            'counts': manifest.get('counts') if isinstance(manifest.get('counts'), dict) else {},
            'mesh': manifest.get('mesh') if isinstance(manifest.get('mesh'), dict) else {},
            'regions': regions, 'feature_sets': feature_sets,
            'semantic_candidates': {
                'contact_pairs': candidates.get('contact_pairs', []) if isinstance(candidates.get('contact_pairs'), list) else [],
                'coupling_pairs': candidates.get('coupling_pairs', []) if isinstance(candidates.get('coupling_pairs'), list) else [],
                'coupling_regions': candidates.get('coupling_regions', []) if isinstance(candidates.get('coupling_regions'), list) else [],
            },
            'assembly': {'parts': parts, 'instances': instances},
            'manifest_integrity': ComputeTools._cad_manifest_integrity(manifest),
            'import_reports': manifest.get('import_reports', []) if isinstance(manifest.get('import_reports'), list) else [],
            'deck_guidance': {
                'include_file': Path(mesh_asset.replace('\\', '/')).name,
                'region_names_are_part_local': True,
                'instance_qualified_references_required': bool(instances),
                'physical_properties_in_mesh_asset': False,
            },
        }

    def solver_capabilities(self,state):
        selected=state.get('solver') or {'id':'mpm','adapter':'mpm','label':'物质点求解器'}
        if selected['adapter']=='mpm': capabilities=self.client.capabilities()
        else:
            item=next((s for s in self.compute_client().installations() if s['id']==selected['id']),None)
            if not item: raise ValueError('当前求解器配置不存在，请在输入框下方重新选择')
            capabilities=item['capabilities']
        return dict(ok=True,summary='已读取当前选定求解器的实际能力。',solver=selected,capabilities=capabilities)

    def _cad_semantic_review(self, root: Path, mesh_asset: str | None):
        """Return a durable review subject for semantic CAD candidates.

        A geometry preview is intentionally allowed to exist before a complete
        deck.  Once that exact mesh is reused by ``create_abaqus_input``,
        contact/coupling candidates must pass the Studio review checkpoint so
        automatic mode cannot silently turn a geometric hint into an
        interaction definition.
        """
        if not mesh_asset:
            return None
        try:
            source, manifest_path, manifest = self._load_cad_manifest(root, str(mesh_asset), require_schema=False)
        except (OSError, ValueError, json.JSONDecodeError):
            return None
        semantic = manifest.get('semantic_candidates')
        if not isinstance(semantic, dict):
            return None
        contacts = [item for item in semantic.get('contact_pairs', [])
                    if isinstance(item, dict) and item.get('regions')]
        couplings = [item for item in semantic.get('coupling_pairs', [])
                     if isinstance(item, dict) and item.get('regions')]
        if not contacts and not couplings:
            return None
        subject_payload = {
            'feature_revision': manifest.get('feature_revision'),
            'contacts': contacts,
            'couplings': couplings,
        }
        subject = hashlib.sha256(json.dumps(
            subject_payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')
        ).encode('utf8')).hexdigest()
        lines = ['当前精确网格的接触与耦合候选。']
        for item in contacts:
            status = '已配对' if item.get('status') == 'ready' else '需要补齐另一侧'
            lines.append(f"接触 {item.get('contact')}: {' / '.join(str(v) for v in item.get('regions', []))}（{status}）")
        for item in couplings:
            status = '已配对' if item.get('status') == 'ready' else '需要补齐控制区或耦合面'
            lines.append(f"耦合 {item.get('coupling')}: {' / '.join(str(v) for v in item.get('regions', []))}（{status}）")
        return {
            'subject': subject,
            'manifest_file': str(manifest_path.relative_to(root)).replace('\\', '/'),
            'description': '\n'.join(lines),
            'contacts': contacts,
            'couplings': couplings,
        }

    @staticmethod
    def _validate_semantic_bindings(semantics: dict | None, deck: str, raw_bindings):
        """Validate explicit CAD-region to deck-set assertions.

        The binding list is optional because a user may intentionally author
        arbitrary Abaqus sets in a raw deck.  When supplied, every assertion is
        checked against the generated manifest and the actual deck text before
        the solver service is contacted.
        """
        if raw_bindings is None:
            return []
        if not isinstance(raw_bindings, list):
            raise ValueError('semantic_bindings 必须是数组；每项包含 region 和 abaqus_name')
        if not isinstance(semantics, dict):
            raise ValueError('semantic_bindings 只能与带 PartiCraft mesh manifest 的 mesh_asset 一起使用')
        regions = {
            str(item.get('name')): item
            for item in semantics.get('regions', [])
            if isinstance(item, dict) and item.get('name')
        }
        assembly = semantics.get('assembly') if isinstance(semantics.get('assembly'), dict) else {}
        instance_names = {
            str(item.get('name'))
            for item in assembly.get('instances', [])
            if isinstance(item, dict) and item.get('name')
        }
        deck_text = str(deck or '').upper()
        confirmed = []
        seen_regions = set()
        for index, item in enumerate(raw_bindings):
            if not isinstance(item, dict):
                raise ValueError(f'semantic_bindings[{index}] 必须是对象')
            region_name = str(item.get('region') or '').strip()
            abaqus_name = str(item.get('abaqus_name') or '').strip()
            instance_name = str(item.get('instance') or '').strip()
            if not region_name or not abaqus_name:
                raise ValueError(f'semantic_bindings[{index}] 必须同时提供 region 和 abaqus_name')
            if region_name in seen_regions:
                raise ValueError(f'semantic_bindings 重复绑定区域：{region_name}')
            region = regions.get(region_name)
            if region is None:
                available = '、'.join(sorted(regions)) or '无'
                raise ValueError(f'语义区域 {region_name} 不存在；当前可用区域：{available}')
            available_names = [
                str(region.get(key))
                for key in ('abaqus_elset', 'abaqus_nset', 'abaqus_surface')
                if isinstance(region.get(key), str) and region.get(key)
            ]
            if abaqus_name not in available_names:
                raise ValueError(
                    f'区域 {region_name} 没有集合 {abaqus_name}；'
                    f'当前实际集合为：{", ".join(available_names) or "无"}'
                )
            if abaqus_name.upper() not in deck_text:
                raise ValueError(
                    f'语义绑定 {region_name} → {abaqus_name} 未在 deck 中找到；'
                    '请先把该实际 NSET/ELSET/SURFACE 名写入输入文件。'
                )
            if instance_name:
                if instance_name not in instance_names:
                    raise ValueError(
                        f'语义绑定指定的 Abaqus 实例 {instance_name} 不存在；'
                        f'当前实例为：{", ".join(sorted(instance_names)) or "无"}'
                    )
                qualified_name = f'{instance_name}.{abaqus_name}'
                if qualified_name.upper() not in deck_text:
                    raise ValueError(
                        f'语义绑定 {region_name} → {qualified_name} 未在 deck 中找到；'
                        '装配层面的集合/表面必须使用 INSTANCE.SET 或 INSTANCE.SURFACE 形式。'
                    )
            seen_regions.add(region_name)
            confirmed.append({
                'region': region_name,
                'abaqus_name': abaqus_name,
                'instance': instance_name or None,
                'purpose': str(item.get('purpose') or '').strip() or None,
                'status': 'confirmed',
            })
        return confirmed

    @staticmethod
    def _cad_topology_confirmation_reasons(manifest: dict | None):
        """Return reasons why a generated mesh needs fresh semantic review."""
        if not isinstance(manifest, dict):
            return []
        reasons = []
        migration = manifest.get('topology_migration')
        if isinstance(migration, dict) and migration.get('requires_agent_or_user_confirmation'):
            reasons.append('topology_migration')
        reports = manifest.get('import_reports')
        if isinstance(reports, list):
            for report in reports:
                if not isinstance(report, dict):
                    continue
                repair = report.get('repair')
                if isinstance(repair, dict) and repair.get('topology_reconfirmation_required'):
                    reasons.extend(
                        str(item) for item in (repair.get('topology_reconfirmation_reasons') or [])
                        if str(item)
                    )
        return list(dict.fromkeys(reasons))

    @staticmethod
    def _cad_deck_binding_report(deck: str, semantics: dict | None, confirmed_bindings=None):
        """Report how a complete deck uses generated CAD region names.

        This is advisory by design.  Abaqus permits user-defined sets and
        arbitrary keyword ordering, so an absent name is a diagnostic rather
        than a validation failure.
        """
        if not isinstance(semantics, dict):
            return None
        text = str(deck or '').upper()
        bindings = []
        unreferenced = []
        for region in semantics.get('regions', []) if isinstance(semantics.get('regions'), list) else []:
            if not isinstance(region, dict):
                continue
            names = [region.get(key) for key in ('abaqus_elset', 'abaqus_nset', 'abaqus_surface')
                     if isinstance(region.get(key), str) and region.get(key)]
            referenced = [name for name in names if str(name).upper() in text]
            item = {
                'name': region.get('name'),
                'feature': region.get('feature'),
                'entity': region.get('entity'),
                'abaqus_names': names,
                'referenced_names': referenced,
                'referenced': bool(referenced),
                'contact': region.get('contact'),
                'coupling': region.get('coupling'),
            }
            bindings.append(item)
            if names and not referenced:
                unreferenced.append(str(region.get('name') or ''))
        candidates = semantics.get('semantic_candidates') if isinstance(semantics.get('semantic_candidates'), dict) else {}
        contacts = [item for item in candidates.get('contact_pairs', []) if isinstance(item, dict)]
        couplings = [item for item in candidates.get('coupling_pairs', []) if isinstance(item, dict)]
        return {
            'schema_version': 'particraft-cad-deck-binding/v1',
            'region_bindings': bindings,
            'unreferenced_named_regions': [name for name in unreferenced if name],
            'contact_candidates': contacts,
            'coupling_candidates': couplings,
            'confirmed_bindings': list(confirmed_bindings or []),
            'notes': [
                '未引用的命名区域仅是提醒，不代表 deck 无效；用户可以在完整 Abaqus 关键字中定义自己的集合。',
                '物性、截面、边界、接触属性、耦合约束和分析步必须由完整 deck 提供，本报告不会自动补写。',
            ],
        }

    def native_invoke(self,name,args,state):
        client=self.compute_client(); current=client.state()
        if name == 'inspect_cad_semantics':
            root = shared._project_root()
            source, manifest_path, manifest = self._load_cad_manifest(root, args.get('mesh_asset'))
            self._validate_cad_mesh_asset(root, source, manifest)
            compact = self._compact_cad_semantics(
                str(source.relative_to(root)).replace('\\', '/'), manifest
            )
            compact['mesh_manifest_file'] = str(manifest_path.relative_to(root)).replace('\\', '/')
            compact['summary'] = (
                f"已读取精确几何语义：{len(compact['regions'])} 个命名区域、"
                f"{len(compact['feature_sets'])} 个特征集合、"
                f"{len(compact['assembly']['parts'])} 个 PART、"
                f"{len(compact['assembly']['instances'])} 个 INSTANCE。"
                "请按返回的 Abaqus 集合名编写完整 deck；材料、截面、边界、接触属性和分析步仍须由 deck 原样提供。"
            )
            return dict(ok=True, **compact)
        if name=='create_abaqus_input':
            if state.get('solver', {}).get('adapter') != 'abaqus':
                raise ValueError('当前工具只用于 Abaqus；请先在输入框下方选择 Abaqus。')
            if state.get('pending'): return self.blocked(state)
            deck = args.get('deck')
            if not isinstance(deck, str) or not deck.strip():
                raise ValueError('Abaqus 输入文件不能为空，请提供完整 .inp 文本。')
            filename = Path(str(args.get('filename') or 'model.inp')).name
            if not filename.lower().endswith('.inp'):
                filename += '.inp'
            if filename in {'.', '..'} or len(filename) > 120:
                raise ValueError('Abaqus 输入文件名无效。')
            payload = dict(schema_version='abaqus-deck/v1', title=str(args.get('title') or 'Abaqus 前处理模型'),
                           deck=deck, assets=list(args.get('assets') or []), assumptions=list(args.get('assumptions') or []))
            if args.get('asset_refs'):
                payload['asset_refs'] = list(args['asset_refs'])
            if args.get('user_subroutine'):
                payload['user_subroutine'] = str(args['user_subroutine'])
            root = shared._project_root()
            mesh_asset = args.get('mesh_asset')
            cad_semantics = None
            cad_manifest = None
            confirmed_bindings = []
            if mesh_asset:
                source = contained(root, str(mesh_asset))
                if source.parent != (root / 'models').resolve() or source.suffix.lower() != '.inp' or not source.is_file():
                    raise ValueError('mesh_asset 必须是当前项目 models/ 下已经生成的 .inp 网格资产')
                asset_name = source.name
                self._validate_mesh_include(deck, asset_name)
                if any(isinstance(item, dict) and item.get('path') == asset_name for item in payload['assets']):
                    raise ValueError(f'网格资产 {asset_name} 已在 assets 中重复引用')
                if any((item == asset_name or isinstance(item, dict) and (item.get('path') == asset_name or item.get('source') == str(source.relative_to(root)).replace('\\', '/'))) for item in payload.get('asset_refs', [])):
                    raise ValueError(f'网格资产 {asset_name} 已重复引用')
                if source.stat().st_size >= EXTERNAL_ASSET_THRESHOLD:
                    payload.setdefault('asset_refs', []).append({'source': str(source.relative_to(root)).replace('\\', '/'), 'path': asset_name})
                else:
                    payload['assets'].append({'path': asset_name, 'content_base64': base64.b64encode(source.read_bytes()).decode('ascii')})
                manifest_path = source.with_name(source.name[:-len('.mesh.inp')] + '.mesh.manifest.json') \
                    if source.name.endswith('.mesh.inp') else None
                if manifest_path is not None and manifest_path.is_file():
                    manifest_source, _, manifest = self._load_cad_manifest(root, str(mesh_asset), require_schema=False)
                    # Once a PartiCraft manifest exists, its revision and asset
                    # evidence are authoritative.  Validation failures must not
                    # be downgraded to an optional advisory report.
                    self._validate_cad_mesh_asset(root, manifest_source, manifest)
                    cad_manifest = manifest
                    cad_semantics = self._compact_cad_semantics(
                        str(source.relative_to(root)).replace('\\', '/'), manifest
                    )
                else:
                    # A user-provided mesh in models/ may not have a PartiCraft
                    # manifest.  Keep full Abaqus passthrough available and
                    # simply omit the optional CAD binding report.
                    cad_semantics = None
            confirmed_bindings = self._validate_semantic_bindings(
                cad_semantics, deck, args.get('semantic_bindings')
            )
            topology_confirmation_reasons = self._cad_topology_confirmation_reasons(cad_manifest)
            if topology_confirmation_reasons and cad_semantics and not confirmed_bindings:
                raise ValueError(
                    '当前网格经过拓扑迁移或 CAD 修复，必须先重新确认当前命名区域后才能生成 Abaqus 输入。'
                    f'原因：{", ".join(topology_confirmation_reasons)}。'
                    'semantic_bindings需声明当前命名区域与实际NSET/ELSET/SURFACE。'
                )
            semantic_review = self._cad_semantic_review(root, str(mesh_asset) if mesh_asset else None)
            if semantic_review:
                current_state = self.workflow()
                if current_state.get('approvals', {}).get('review') != semantic_review['subject']:
                    blocked = self.checkpoint(
                        'review', '确认接触与耦合候选', semantic_review['description'], [
                            dict(label='保留当前候选并继续生成输入',
                                 description='按当前网格中的候选继续；最终 deck 仍需包含完整的接触/耦合属性。', action='continue'),
                            dict(label='先调整区域或配对',
                                 description='修改命名区域后重新生成网格，再继续生成输入。', action='revise'),
                        ], subject_override=semantic_review['subject'],
                    )
                    if blocked:
                        return blocked
            target = root/'inputs'/filename
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(deck.replace('\r\n','\n').replace('\r','\n').rstrip()+'\n', encoding='utf8')
            persisted_assets = set()
            for asset in payload['assets']:
                if not isinstance(asset, dict) or not isinstance(asset.get('path'), str):
                    raise ValueError('Abaqus 辅助输入文件必须包含 path 和 content 或 content_base64')
                has_text = isinstance(asset.get('content'), str)
                has_base64 = isinstance(asset.get('content_base64'), str)
                if has_text == has_base64:
                    raise ValueError('Abaqus 辅助输入文件必须且只能提供 content 或 content_base64')
                asset_path = (target.parent/asset['path']).resolve()
                if not asset_path.is_relative_to(target.parent.resolve()):
                    raise ValueError('Abaqus 辅助输入文件路径不能越过当前 inputs 目录')
                asset_key = str(asset_path.relative_to(target.parent.resolve())).replace('\\', '/')
                if asset_key in persisted_assets:
                    raise ValueError(f'Abaqus 辅助输入文件重复：{asset["path"]}')
                persisted_assets.add(asset_key)
                asset_path.parent.mkdir(parents=True, exist_ok=True)
                if has_text:
                    asset_path.write_text(asset['content'], encoding='utf8')
                else:
                    try:
                        asset_path.write_bytes(base64.b64decode(asset['content_base64'].encode('ascii'), validate=True))
                    except (UnicodeEncodeError, ValueError, binascii.Error) as exc:
                        raise ValueError(f'Abaqus 辅助输入文件 {asset["path"]} 的 Base64 无效') from exc
            for reference in payload.get('asset_refs', []):
                if isinstance(reference, str):
                    source_relative, target_relative = reference, Path(reference.replace('\\', '/')).name
                elif isinstance(reference, dict):
                    source_relative = reference.get('source')
                    target_relative = reference.get('path') or Path(str(source_relative or '').replace('\\', '/')).name
                else:
                    raise ValueError('Abaqus asset_ref 必须是路径字符串或 source/path 对象')
                if not isinstance(source_relative, str) or not source_relative.strip():
                    raise ValueError('Abaqus asset_ref.source 无效')
                source_file = (root / source_relative).resolve()
                if not source_file.is_relative_to(root.resolve()) or not source_file.is_file():
                    raise ValueError(f'Abaqus asset_ref.source 不存在或越过当前项目：{source_relative}')
                target_file = (target.parent / str(target_relative).replace('\\', '/')).resolve()
                if not target_file.is_relative_to(target.parent.resolve()):
                    raise ValueError('Abaqus asset_ref.path 不能越过当前 inputs 目录')
                asset_key = str(target_file.relative_to(target.parent.resolve())).replace('\\', '/')
                if asset_key in persisted_assets:
                    raise ValueError(f'Abaqus 辅助输入文件目标重复：{target_relative}')
                persisted_assets.add(asset_key)
                target_file.parent.mkdir(parents=True, exist_ok=True)
                import shutil
                shutil.copy2(source_file, target_file)
            try:
                uploaded = client.upload_model(payload)
                validation = client.validate_model(uploaded['file_id'], state['solver']['id'])
            except Exception as exc:
                atomic_json(root/'reports'/'abaqus前处理.json', dict(
                    profile='abaqus-deck/v1', title=payload['title'], input_file=str(target.relative_to(root)).replace('\\', '/'),
                    status='validation_failed', error=str(exc), assumptions=payload['assumptions'],
                    user_subroutine=payload.get('user_subroutine'), mesh_asset=str(mesh_asset) if mesh_asset else None,
                    asset_refs=payload.get('asset_refs', [])))
                raise
            report = dict(profile='abaqus-deck/v1', title=payload['title'], input_file=str(target.relative_to(root)).replace('\\','/'),
                          assumptions=payload['assumptions'], validation=validation,
                          user_subroutine=payload.get('user_subroutine'),
                          mesh_asset=str(mesh_asset) if mesh_asset else None,
                          asset_refs=payload.get('asset_refs', []))
            if cad_semantics:
                report['cad_semantics'] = cad_semantics
                report['cad_deck_binding'] = self._cad_deck_binding_report(
                    deck, cad_semantics, confirmed_bindings
                )
                if confirmed_bindings:
                    report['semantic_bindings'] = confirmed_bindings
                if topology_confirmation_reasons:
                    report['topology_reconfirmation'] = {
                        'required': True,
                        'reasons': topology_confirmation_reasons,
                        'status': 'confirmed',
                    }
            atomic_json(root/'reports'/'abaqus前处理.json', report)
            response = dict(ok=True, summary='Abaqus 输入文件已生成并通过基础结构校验，尚未提交求解。',
                        title=payload['title'], input_file=report['input_file'], validation_summary=validation.get('prepared', validation.get('parameters', {})),
                        include_dependencies=(validation.get('prepared') or {}).get('include_dependencies', []),
                        node_count=validation.get('node_count', 0), element_count=validation.get('element_count', 0),
                        validation_id=validation.get('validation_id'))
            if cad_semantics:
                response['cad_semantics'] = cad_semantics
                response['cad_deck_binding'] = report['cad_deck_binding']
                if confirmed_bindings:
                    response['semantic_bindings'] = confirmed_bindings
                if topology_confirmation_reasons:
                    response['topology_reconfirmation'] = {
                        'required': True,
                        'reasons': topology_confirmation_reasons,
                        'status': 'confirmed',
                    }
            return response
        if name=='check_abaqus_input':
            if state.get('solver', {}).get('adapter') != 'abaqus':
                raise ValueError('当前工具只用于 Abaqus；请先在输入框下方选择 Abaqus。')
            validation_id = str(args.get('validation_id') or current.get('validation_id') or '')
            if not validation_id:
                raise ValueError('当前对话还没有已校验的 Abaqus 输入，请先调用 create_abaqus_input。')
            result = client.preflight(validation_id)
            if result.get('status') != 'passed':
                return dict(ok=False, status='failed', summary='本机 Abaqus 未通过输入文件数据检查。',
                            validation_id=validation_id, installation=result.get('installation'),
                            diagnostics=result.get('diagnostics') or result.get('message'),
                            diagnostic_summary=result.get('diagnostic_summary'),
                            diagnostic_report=result.get('diagnostic_report'),
                            artifacts=result.get('artifacts', []))
            return dict(ok=True, status=result.get('status'), summary='本机 Abaqus 已通过输入文件数据检查，尚未执行正式求解。',
                        validation_id=validation_id, installation=result.get('installation'), elapsed_seconds=result.get('elapsed_seconds'),
                        artifacts=result.get('artifacts', []), diagnostic_report=result.get('diagnostic_report'))
        if name=='inspect_abaqus_input':
            if state.get('solver', {}).get('adapter') != 'abaqus':
                raise ValueError('当前工具只用于 Abaqus；请先在输入框下方选择 Abaqus。')
            validation_id = str(args.get('validation_id') or current.get('validation_id') or '')
            if not validation_id:
                raise ValueError('当前对话还没有已校验的 Abaqus 输入，请先调用 create_abaqus_input。')
            result = client.inspect_abaqus(validation_id)
            return dict(ok=True, summary=f'已读取 Abaqus 输入结构，共 {result.get("block_count", 0)} 个关键字块；原始内容未被修改。', **result)
        if name=='edit_abaqus_input':
            if state.get('solver', {}).get('adapter') != 'abaqus':
                raise ValueError('当前工具只用于 Abaqus；请先在输入框下方选择 Abaqus。')
            validation_id = str(args.get('validation_id') or current.get('validation_id') or '')
            if not validation_id:
                raise ValueError('当前对话还没有已校验的 Abaqus 输入，请先调用 create_abaqus_input。')
            operations = args.get('operations')
            if not isinstance(operations, list) or not operations:
                raise ValueError('至少需要一个明确的 Abaqus 局部编辑操作。')
            result = client.edit_abaqus(validation_id, operations, args.get('title'))
            root = shared._project_root()
            report_path = root/'reports'/'abaqus前处理.json'
            input_file = 'inputs/model.inp'
            previous = {}
            if report_path.is_file():
                try:
                    previous = json.loads(report_path.read_text(encoding='utf8'))
                    input_file = str(previous.get('input_file') or input_file)
                except (OSError, json.JSONDecodeError):
                    pass
            target = (root/input_file).resolve()
            if not target.is_relative_to(root.resolve()):
                raise ValueError('Abaqus 输入文件只能保存到当前项目目录')
            client.download_validation_input(result['validation_id'], target)
            next_report = dict(
                profile='abaqus-deck/v1', title=result.get('title') or previous.get('title'), input_file=input_file,
                revision_of=validation_id, validation_id=result['validation_id'], prepared=result.get('prepared', {}),
            )
            # Preserve the CAD hand-off across immutable deck revisions.  The
            # deck may have changed keyword blocks, so recompute the advisory
            # name-usage report from the downloaded revision instead of
            # copying the old binding status.
            cad_semantics = previous.get('cad_semantics')
            if isinstance(cad_semantics, dict):
                next_report['cad_semantics'] = cad_semantics
                previous_bindings = previous.get('semantic_bindings')
                confirmed_bindings = []
                if previous_bindings is not None:
                    try:
                        confirmed_bindings = self._validate_semantic_bindings(
                            cad_semantics, target.read_text(encoding='utf8'), previous_bindings
                        )
                    except ValueError as exc:
                        next_report['semantic_binding_error'] = str(exc)
                next_report['cad_deck_binding'] = self._cad_deck_binding_report(
                    target.read_text(encoding='utf8'), cad_semantics, confirmed_bindings
                )
                if previous_bindings is not None:
                    next_report['semantic_bindings'] = previous_bindings
            for key in ('assumptions', 'user_subroutine', 'mesh_asset', 'asset_refs', 'topology_reconfirmation'):
                if key in previous:
                    next_report[key] = previous[key]
            atomic_json(report_path, next_report)
            response = dict(ok=True, summary='Abaqus 输入已创建新的局部编辑版本，未命中的关键字保持不变。diff列出修改前后关键字、块索引和行号。',
                        validation_id=result['validation_id'], revision_of=validation_id, input_file=input_file,
                        block_count=result.get('summary', {}).get('block_count', 0), diff=result.get('diff', {}),
                        inspection=result.get('summary', {}), prepared=result.get('prepared', {}))
            if isinstance(cad_semantics, dict):
                response['cad_semantics'] = cad_semantics
                response['cad_deck_binding'] = next_report['cad_deck_binding']
                if 'semantic_bindings' in next_report:
                    response['semantic_bindings'] = next_report['semantic_bindings']
                if 'semantic_binding_error' in next_report:
                    response['semantic_binding_error'] = next_report['semantic_binding_error']
            return response
        if name=='create_fem_model':
            if state.get('pending'): return self.blocked(state)
            def prepare(_):
                model=args['model']; upload=client.upload_model(model)
                result=client.validate_model(upload['file_id'],state['solver']['id'])
                root=shared._project_root(); report=root/'reports';report.mkdir(exist_ok=True)
                rows=[['求解软件',state['solver']['label']],['分析','小变形线弹性静力'],['单位','m / N / Pa'],['节点数',str(result['node_count'])],['单元数',str(result['element_count'])]]
                rows += [['弹性模量',str(model['material']['E'])+' Pa'],['泊松比',str(model['material']['nu'])]]
                mesh=model['mesh']
                if mesh['type']=='box': rows += [['模型尺寸',str(mesh['size'])+' m'],['模型起点',str(mesh.get('origin',[0,0,0]))+' m'],['各方向单元数',str(mesh['divisions'])],['单元类型','八节点六面体']]
                else: rows += [['单元类型','八节点六面体' if mesh['cell_type']=='hex8' else '四节点四面体'],['网格定义','完整节点坐标和单元连接保存在输入文件中']]
                def region(item): return ('XYZ'[item['axis']]+' = '+str(item['value'])+' m 平面') if 'axis' in item else str(len(item['nodes']))+' 个明确选定的节点'
                rows += [[f'约束 {i+1}',region(bc)+'；固定 '+','.join('XYZ'[a] for a in bc['components'])+' 方向'] for i,bc in enumerate(model['constraints'])]
                rows += [[f'载荷 {i+1}',region(load)+'；总合力 '+str(load['force'])+' N，按所选节点均分'] for i,load in enumerate(model['loads'])]
                table='| 参数 | 数值 |\n|---|---|\n'+'\n'.join('| '+str(k)+' | '+str(v).replace('|','\\|')+' |' for k,v in rows)
                ledger=dict(parameters=model,assumptions=model.get('assumptions',[]),table=table,report_path=str(report/'模型参数表.md'))
                atomic_json(report/'parameters.json',ledger)
                (report/'模型参数表.md').write_text(table+'\n\n假设：\n'+'\n'.join('- '+str(a) for a in ledger['assumptions'])+'\n\n完整输入保存在当前任务 inputs 目录。',encoding='utf8')
                return dict(ok=True,summary='当前有限元模型已校验并准备显示，请检查右侧网格。',node_count=result['node_count'],element_count=result['element_count'],parameter_ledger=ledger)
            return self.mutate(prepare,args,editing=True)
        if name=='set_result_view':
            job_id=current.get('job_id')
            if not job_id: raise ValueError('当前对话没有有限元结果')
            manifest=client.results(job_id); field=args['field']
            if field not in [f['key'] for f in manifest['fields']]: raise ValueError('当前结果没有此物理量，可用：'+', '.join(f['key'] for f in manifest['fields']))
            phase=args.get('phase','all')
            if phase!='all' and phase not in manifest.get('phases',[]): raise ValueError('该材料不存在')
            frame=args.get('frame','last'); frame=0 if frame=='first' else len(manifest['frames'])-1 if frame=='last' else frame
            if type(frame) is not int or not 0<=frame<len(manifest['frames']): raise ValueError('时间帧不存在')
            return self.publish_result_view(dict(jobId=job_id,backend='compute',field=field,phase=phase,frame=frame))
        if name in ('get_results','get_job_status','cancel_job','download_result'):
            job_id=current.get('job_id')
            if not job_id or args.get('job_id','current') not in ('current',job_id): raise ValueError('当前对话没有该计算任务')
            if name=='cancel_job':
                client.call('POST',f'/v1/jobs/{job_id}/cancel',{})
                return dict(ok=True,summary='已请求取消当前计算。')
            if name=='get_job_status':
                job=client.status(job_id)
                return dict(ok=True,summary=job['message'],status=job['status'],elapsed_seconds=job.get('elapsed_seconds'))
            manifest=client.results(job_id)
            if name=='download_result':
                name=args['filename']
                if name not in [a['filename'] for a in manifest['artifacts']]: raise ValueError('文件不属于当前结果清单')
                path=shared._project_root()/'results'/job_id/name
                return shared._opened_result(path)
            if not manifest.get('frames'):
                return dict(ok=True, summary='Abaqus 已完成分析，但当前轻量预览器没有可显示的场帧；原始 ODB 和报告仍可下载。',
                            fields=manifest.get('fields', []), frame_count=0, ranges={},
                            artifacts=manifest.get('artifacts', []), raw_results_only=bool(manifest.get('raw_results_only')),
                            notes=manifest.get('notes', []), preview_error=manifest.get('preview_error'))
            frame=client.call('GET',f"/v1/jobs/{job_id}/frames/{len(manifest['frames'])-1}")
            ledger_path=shared._project_root()/'reports/parameters.json'
            return dict(ok=True,summary='已读取本地真实有限元结果。',fields=manifest['fields'],frame_count=len(manifest['frames']),ranges=frame['ranges'],artifacts=manifest['artifacts'],
                        parameter_ledger=json.loads(ledger_path.read_text(encoding='utf8')) if ledger_path.exists() else {})
        if name=='submit_job':
            if state.get('pending'): return self.blocked(state)
            if not current.get('validation_id'): raise ValueError('请先创建当前有限元模型')
            # The selected installation is enforced server-side at submission too.
            for stage,title,description in [('geometry','请确认当前有限元模型','检查右侧形状与尺寸。'),('discretization','请确认有限元网格','检查单元尺寸，选择保持或加密。'),('physics','请确认材料与载荷并开始计算','参数表已保存；确认材料、约束与合力的方向和大小。')]:
                blocked=self.checkpoint(stage,title,description)
                if blocked: return blocked
            def submit(_):
                job=client.call('POST','/v1/jobs',dict(validation_id=current['validation_id'],idempotency_key=args.get('idempotency_key') or current['validation_id'],installation_id=state['solver']['id']))
                return dict(ok=True,summary='已提交运行，可在作业管理器查看进度。',status=job['status'],
                            job_link=f"tianix-job:compute:{job['job_id']}")
            return self.mutate(submit,args)
        if state.get('solver', {}).get('adapter') == 'abaqus':
            raise ValueError('当前选择的是Abaqus，此操作不接受其完整输入；create_abaqus_input支持完整.inp。')
        raise ValueError('当前选择的是有限元求解器，此操作属于MPM接口。')



