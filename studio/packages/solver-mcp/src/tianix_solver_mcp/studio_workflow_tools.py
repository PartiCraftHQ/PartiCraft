"""User intent, decisions, mutation leases and public solver submission."""
from __future__ import annotations

import json
import hashlib
from pathlib import Path
from . import server as shared
from .input_yaml import load_native_yaml
from .parameter_report import parameter_report
from . import native_geometry
from . import engineering, integration_tools
from . import request_intent
from tianix_solver_sdk.workspace import atomic_json


class WorkflowTools:
    def blocked(self, state):
        return {'ok': True, 'status': 'awaiting_user', 'summary': '选择卡片已显示，正在等待您的决定。',
                'question': state['pending']['title'], 'pending': state['pending']}

    def checkpoint(self, stage, title, description, options=None, force=False, subject_override=None,
                   user_messages=None):
        expected_revision = self.intent_revision
        state = self.workflow()
        if state.get('intentRevision', 0) != expected_revision:
            return dict(ok=True, status='superseded', summary='用户已提出新的要求，当前操作已在安全边界结束。请按最新要求继续，不再提出旧问题。')
        # Keep one human-context snapshot for interpretation, subject and card
        # provenance. A later read must not rebind an old question to new text.
        messages = (request_intent.human_requests(getattr(self, 'metadata', {}).get('agent-session-id'), state)
                    if user_messages is None else user_messages)
        intent = self.user_intent(state, messages)
        if stage == 'physics' and intent['hold'] and not force:
            return self.submission_hold(intent)
        # Internal stage transitions are not questions. The Agent explicitly
        # requests a decision only when an actual uncertainty warrants it.
        if stage != 'physics' and not force:
            return None
        value = subject_override or self.subject(state, stage)
        subject = str(value) if force else self.decision_subject(value, intent)
        if state.get('approvals', {}).get(stage) == subject or any(
                item.get('accepted') and item.get('stage') == stage and item.get('subject') == subject
                for item in state.get('history', [])):
            return None
        if stage == 'physics' and not force:
            if state.get('mode') == 'automatic' or intent.get('semantic_run'):
                return None
            description = self.submission_description(subject_override) or description
            description += '\n\n确认后开始计算。需要调整时，请选择修改并说明要求。'
        origin = dict(**messages[-1], context_sha256=request_intent.signature(messages)) if messages else None
        state = self.workflow('/request', stage=stage, subject=subject, title=title, description=description,
            options=options or [dict(label='使用当前设置并继续', description='保留右侧所示的当前版本。', action='continue'),
                               dict(label='先调整后再继续', description='请在自定义输入中说明需要改变的内容。', action='revise')],
            force=True, userRequest=origin, expectedIntentRevision=expected_revision)
        if state.get('intentRevision', 0) != expected_revision:
            return dict(ok=True, status='superseded', summary='用户已提出新的要求，旧确认问题未发布。请按最新要求继续。')
        return self.blocked(state) if state.get('pending') else None

    @staticmethod
    def submission_hold(intent):
        source = intent['hold_source']
        return dict(ok=True, status='awaiting_user',
                    summary='根据当前对话的意图判断，本阶段暂不提交。可以继续准备或展示成果；收到后续要求后重新结合上下文判断。',
                    hold_source=source,
                    recovery='这是当前阶段判断，不是长期禁令。用户检查后的反馈、继续要求或新的结果目标都应重新解释，不要求解除口令；先前“给我检查”不能被无限沿用。')

    def _session_id(self, root=None):
        session = getattr(self, 'metadata', {}).get('agent-session-id')
        if session:
            return session
        if root is None:
            root = shared._project_root()
        conv = Path(root) / 'conversation.json'
        if conv.is_file():
            try:
                return json.loads(conv.read_text(encoding='utf8')).get('sessionId')
            except (OSError, ValueError):
                return None
        return None

    def user_intent(self, state, messages=None):
        """Resolve only the current human context; old stage requests cannot latch.

        Semantic assessment is made by the existing Agent and backed by actual
        user text. A new or edited human request invalidates both run and hold
        interpretations until that context is assessed again. Unassessed intent
        still stops at the final input confirmation, in either automation mode.
        """
        session = self._session_id()
        if messages is None:
            messages = request_intent.human_requests(session, state)
        intent = dict(revision=request_intent.signature(messages), hold=False,
                      authorized=False, semantic_run=False, hold_source=None,
                      scope='unassessed', purpose='unspecified')
        if not messages:
            return intent
        assessment = request_intent.assessments(shared._project_root(), messages).get(messages[-1]['message_id'])
        if assessment:
            scope = assessment['scope']
            intent.update(hold=scope == 'hold', authorized=scope == 'run', semantic_run=scope == 'run',
                          scope=scope, purpose=assessment['purpose'], interpretation=assessment)
            if scope == 'hold':
                latest = messages[-1]
                intent['hold_source'] = dict(message_id=latest['message_id'], message=latest['text'],
                                             clause=latest['text'], interpretation=assessment['rationale'])
        return intent

    def interpret_user_request(self, args, state):
        messages = request_intent.human_requests(self._session_id(), state)
        try:
            value = request_intent.record(shared._project_root(), messages, args)
        except request_intent.IntentEvidenceError as error:
            error.details = request_intent.evidence_context(messages, state)
            raise
        return dict(ok=True, summary='已记录基于真实用户原话的意图判断。', interpretation=value,
                    execution_scope=value['scope'], purpose=value['purpose'])

    @staticmethod
    def decision_subject(value, intent):
        return hashlib.sha256(json.dumps([value, intent['revision']], sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    def geometry_subject(self, state, parameters=None):
        root = shared._project_root()
        native = native_geometry.task_result(root)
        if (native.get('task') or {}).get('status') in ('queued', 'running'):
            raise ValueError('当前几何仍在生成，请等待当前任务完成后再离散或提交。')
        doc_state = engineering._document(root, native.get('document'))
        documents = doc_state.get('documents', [])
        if documents:
            return [dict(document=item.get('uid') or item.get('name'), units=item.get('units'),
                         fallback_version=(item.get('sha256') or (native.get('document') or {}).get('revision'))
                         if any(not feature.get('shape_fingerprint') for feature in item.get('features', [])) else None,
                         objects=[{key: feature.get(key) for key in
                                   ('name', 'shape_fingerprint', 'global_placement', 'placement', 'visible')}
                                  for feature in item.get('features', [])]) for item in documents]
        if state.get('geometryId'):
            return state['geometryId']
        params = parameters or {}
        if any(k in params for k in ('mpm', 'fluid', 'rigids', 'coupling', 'stages')):
            return {key: params.get(key) for key in ('grid', 'mpm', 'fluid', 'rigids', 'coupling', 'boundary')}
        return {key: params.get(key) for key in ('grid', 'particles', 'water', 'contact', 'rigid_bodies')}

    def geometry_checkpoint(self, parameters=None):
        # Compatibility callers may still use this method. Geometry no longer
        # causes an automatic questionnaire; the Agent asks about real issues.
        return None

    @staticmethod
    def require_simulation_geometry(root, validation_id=None):
        native = native_geometry.task_result(root)
        task = native.get('task') or {}
        if task.get('status') in ('queued', 'running'):
            return None, dict(ok=False, status='geometry_in_progress',
                summary='建模还在进行，请等待原生模型保存并发布后再准备计算。',
                task_id=task.get('task_id'))
        document = engineering._document(root, native.get('document'))
        if validation_id:
            if engineering.validation_geometry_is_current(root, validation_id, document):
                return dict(document=document), None
            return None, dict(ok=False, status='model_validation_required',
                summary='此次校验没有绑定当前模型，或模型已经修改。请保存当前模型并重新校验，再提交计算。')
        geometry = engineering.simulation_geometry(root, document)
        if not geometry:
            from . import precision_cad
            next_hint = (
                '使用 create_precision_cad_model 或 run_project_python (particraft_cad.sdk) 建立并发布精确几何模型；完成后核对实际对象和尺寸。'
                if precision_cad.independent()
                else '使用 run_native_geometry 建模或 import_native_geometry 导入；完成后核对实际对象和尺寸。'
            )
            return None, dict(ok=False, status='model_required',
                summary='请先建立或导入与本算例一致的真实模型，并保存到右侧工程树，再准备计算。',
                next_step=next_hint)
        return dict(document=document, sources=geometry), None

    def discretization_checkpoint(self, result):
        data = result.get('discretization')
        if not result.get('ok') or not data:
            return result
        blocked = self.checkpoint('discretization', '请确认网格与粒子离散结果',
                                  json.dumps({key: data.get(key) for key in ('units', 'grid', 'particles', 'validation')}, ensure_ascii=False),
                                  subject_override=data)
        # Keep completed output and task handles available while showing the card.
        return {**result, **blocked} if blocked else result

    def submission_description(self, validation_id=None):
        root = shared._project_root()
        public = integration_tools._load(root)
        identity = validation_id if validation_id not in (None, 'current') else public.get('validation_id')
        record = public.get('validations', {}).get(identity, {})
        if not record.get('input_path'):
            return None
        envelope = json.loads(Path(record['input_path']).read_text(encoding='utf8'))
        parameters = envelope.get('document', {}).get('parameters', {})
        summary = parameter_report(parameters, [])['table'].rstrip()
        receipt = integration_tools._preview_receipt(root, identity)
        preview = native_geometry.read_json(receipt)
        if (record.get('solver') or {}).get('id') == integration_tools.UNIFIED_SOLVER_ID:
            from particraft_preprocessing import preview_cache
            try:
                _, binding = preview_cache.frozen_source(root, identity, record, workspace_id=public.get('workspace_id'))
                preview_cache.committed(root, preview, binding)
            except preview_cache.CACHE_ERRORS:
                return summary
        if not preview and identity == public.get('validation_id'):
            preview = public.get('input_preview')
        if not isinstance(preview, dict):
            return summary
        counts = [
            f'{preview[key]:,} 个{label}'
            for key, label in (('cells', '网格单元'), ('particles', '初始物质点'))
            if type(preview.get(key)) is int and preview[key] > 0
        ]
        if counts:
            summary += '\n\n离散预览：' + '、'.join(counts) + '。'
        if preview.get('view_links'):
            summary += '\n\n' + ' · '.join(preview['view_links'])
        return summary

    def public_solver_invoke(self, name, args, state):
        root = shared._project_root()
        if (name in ('show_solver_result', 'open_solver_result') and ('manifest_revision' in args or args.get('field_id'))
                and not args.get('manifest_path') and not args.get('run_result_path')):
            from .studio_result_tools import view_guard
            guard = view_guard(self, root, state, args.get('job_id', 'current'))
            return integration_tools.invoke(root, name, args, self, view_guard=guard)
        from tianix_solver_sdk.distribution import preprocessing_only
        preparation_only = preprocessing_only()
        validating = (
            name in {'validate_solver_input', 'create_model', 'run_simulation'}
            or (name == 'compose_solver_case' and args.get('validate', True) is not False)
        )
        submitting = name in {'submit_solver_job', 'submit_job'}
        if not (validating or submitting) or (preparation_only and (submitting or name == 'run_simulation')):
            return integration_tools.invoke(root, name, args, self)
        if state.get('pending'):
            return self.blocked(state)
        if submitting or name == 'run_simulation':
            intent = self.user_intent(state)
            if intent['hold']:
                return self.submission_hold(intent)
        public = integration_tools._load(root)
        if submitting:
            blocked = integration_tools.stale_validation_error(root, public, args)
            if blocked:
                return blocked
        parameters = args.get('parameters')
        if parameters is None and args.get('input_yaml'):
            try:
                parameters = load_native_yaml(args['input_yaml'])
            except Exception as error:
                if validating:
                    integration_tools.mark_validation_stale(root, name, failure=error)
                raise
        if submitting:
            identity = args.get('validation_id', 'current')
            identity = public.get('validation_id') if identity == 'current' else identity
            record = public.get('validations', {}).get(identity, {})
            if not record.get('input_path'):
                return integration_tools.invoke(root, name, args, self)
            if record.get('input_path'):
                parameters = json.loads(Path(record['input_path']).read_text(encoding='utf8')).get('document', {}).get('parameters')
        try:
            model, blocked = self.require_simulation_geometry(root, identity if submitting else None)
        except Exception as error:
            if validating:
                integration_tools.mark_validation_stale(root, name, failure=error)
            raise
        if blocked:
            if validating and blocked.get('ok') is False:
                integration_tools.mark_validation_stale(root, name, failure=blocked)
            return blocked
        if validating:
            # Separate validation from the final submission decision so the
            # convenience alias resumes without revalidating unchanged input.
            cache_path = root / '.mpm-studio/run-validation.json'
            signature = self.decision_subject(dict(args=args, geometry=self.geometry_subject(self.workflow(), parameters)), self.user_intent(state))
            cached = native_geometry.read_json(cache_path) if name == 'run_simulation' else {}
            if (cached.get('signature') == signature and cached.get('validation_id') in public.get('validations', {})
                    and not integration_tools.stale_validation_error(root, public, cached)):
                result = cached['result']
                args = {**args, 'validation_id': cached['validation_id']}
            else:
                result = integration_tools.invoke(root, 'create_model' if name == 'run_simulation' else name,
                                                  args, self, model=model)
                if name == 'run_simulation' and result.get('ok'):
                    atomic_json(cache_path, dict(signature=signature, validation_id=result['validation_id'], result=result))
            if not result.get('ok'):
                return result
            if name != 'run_simulation':
                return result
            public = integration_tools._load(root)
            args = {**args, 'validation_id': args.get('validation_id', 'current')}
        identity = args.get('validation_id', 'current')
        identity = public.get('validation_id') if identity == 'current' else identity
        preview = (public.get('input_preview') or {}) if identity == public.get('validation_id') else {}
        params = parameters or {}
        is_unified = any(k in params for k in ('mpm', 'fluid', 'rigids', 'coupling'))
        if is_unified:
            disc_desc = dict(grid=params.get('grid'), mpm=params.get('mpm'), fluid=params.get('fluid'),
                             rigids=params.get('rigids'), preview=preview)
            disc_subj = dict(grid=params.get('grid'), mpm=params.get('mpm'), fluid=params.get('fluid'),
                             rigids=params.get('rigids'), coupling=params.get('coupling'),
                             geometry=self.geometry_subject(self.workflow(), parameters))
        else:
            disc_desc = dict(grid=params.get('grid'), particles=params.get('particles'),
                             water=params.get('water'), preview=preview)
            disc_subj = dict(grid=params.get('grid'), particles=params.get('particles'),
                             water=params.get('water'), contact=params.get('contact'),
                             rigid_bodies=params.get('rigid_bodies'),
                             geometry=self.geometry_subject(self.workflow(), parameters))
        blocked = self.checkpoint('discretization', '请确认网格与粒子离散设置',
                                  json.dumps(disc_desc, ensure_ascii=False),
                                  subject_override=disc_subj)
        if blocked:
            return blocked
        blocked = self.checkpoint('physics', '请确认物理条件并开始计算', '请检查当前计算参数。', subject_override=identity)
        if blocked:
            return blocked
        return integration_tools.invoke(root, 'submit_solver_job' if name == 'run_simulation' else name, args, self)

    @staticmethod
    def subject(state, stage):
        if state.get('solver', {}).get('adapter', 'mpm') != 'mpm': return state.get('validationId') or state.get('geometryId') or 'current-native-model'
        return ((state.get('particleSignature') or state.get('particleSetId') or state.get('validationId')) if stage == 'particles'
                else (state.get('validationId') or state.get('geometryId') or 'physics-draft') if stage == 'physics'
                else state.get('geometryId') or 'current-task')

    def mutate(self, handler, args, editing=False):
        lease = self.workflow('/acquire', editing=editing)['lease']
        try:
            result = handler(args)
        except Exception as exc:
            self.workflow('/release', lease=lease, error=str(exc)); raise
        self.workflow('/release', lease=lease)
        return result


def parameter_summary(ledger):
    data = ledger.get('parameters', {}) if isinstance(ledger, dict) else {}
    if not isinstance(data, dict):
        data = {}
    is_unified = any(k in data for k in ('mpm', 'fluid', 'rigids', 'time'))
    if is_unified:
        time_cfg = data.get('time') if isinstance(data.get('time'), dict) else {}
        dt_val = time_cfg.get('initial_dt_s', time_cfg.get('max_dt_s', '自适应'))
        parts = [f"计算时长：{time_cfg.get('end_s', '未指定')} s；时间步长：{dt_val} s。"]
        mpm_cfg = data.get('mpm') if isinstance(data.get('mpm'), dict) else {}
        if mpm_cfg:
            mat = mpm_cfg.get('material') if isinstance(mpm_cfg.get('material'), dict) else {}
            if not mat and isinstance(mpm_cfg.get('regions'), list) and mpm_cfg['regions']:
                first_reg = mpm_cfg['regions'][0]
                if isinstance(first_reg, dict) and isinstance(first_reg.get('material'), dict):
                    mat = first_reg['material']
            parts.append(
                f"固体密度：{mat.get('density_kg_m3', '求解器默认值')} kg/m³；"
                f"弹性模量：{mat.get('E_pa', '按本构模型')} Pa；泊松比：{mat.get('nu', '按本构模型')}。"
            )
        fluid_cfg = data.get('fluid') if isinstance(data.get('fluid'), dict) else {}
        if fluid_cfg:
            fmat = fluid_cfg.get('material') if isinstance(fluid_cfg.get('material'), dict) else {}
            parts.append(f"水体密度：{fmat.get('density_kg_m3', 1000)} kg/m³。")
        rigids_cfg = data.get('rigids') if isinstance(data.get('rigids'), list) else []
        if rigids_cfg:
            parts.append(f"刚体部件：{len(rigids_cfg)} 个。")
        loads_cfg = data.get('loads') if isinstance(data.get('loads'), dict) else {}
        grav = loads_cfg.get('gravity_m_s2', loads_cfg.get('body_acceleration'))
        parts.append('重力加速度：' + str(grav) + ' m/s²。')
        if ledger.get('assumptions'):
            parts.append('假设：' + '；'.join(str(item) for item in ledger['assumptions']))
        return '\n'.join(parts)
    material = data.get('material', {})
    solver = data.get('solver', {})
    parts = [f"计算时长：{solver.get('total_time', '未指定')} s；时间步长：{solver.get('dt', '未指定')} s。"]
    if data.get('particles', {}).get('enabled'):
        parts.append(f"固体密度：{material.get('density', '求解器默认值')} kg/m³；弹性模量：{material.get('E', '按本构模型')} Pa；泊松比：{material.get('nu', '按本构模型')}。")
    if data.get('water', {}).get('enabled'): parts.append(f"水体密度：{data['water'].get('density', 1000)} kg/m³。")
    parts.append('体加速度：'+str(data.get('loads', {}).get('body_acceleration'))+' m/s²。')
    if ledger.get('assumptions'): parts.append('假设：'+'；'.join(str(item) for item in ledger['assumptions']))
    return '\n'.join(parts)
