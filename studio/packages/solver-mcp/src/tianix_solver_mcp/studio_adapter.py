"""Studio adapter assembly, bridge transport and tool dispatch."""
from __future__ import annotations

import json
import os
from urllib.request import ProxyHandler, Request, build_opener
from urllib.error import HTTPError
from tianix_solver_sdk.integration import normalize_loopback_url
from tianix_solver_sdk.workspace import read_json_resilient
from . import server as shared
from .compute_tools import ComputeTools
from . import native_geometry
from . import native_cad_import
from . import precision_cad
from . import native_import
from . import project_python
from . import numeric_expressions
from . import discretization
from . import integration_tools
from . import engineering
from . import request_intent
from . import conversation_assets
from . import environment_tools
from . import web_tools
from .task_feedback import TaskFeedback
from .studio_tool_contracts import DISCRETIZATION_TOOL_NAMES, ENVIRONMENT_TOOL_NAMES, NATIVE_GEOMETRY_TOOL_NAMES, RETIRED_GEOMETRY_TOOLS, SOLVER_INDEPENDENT_TOOL_NAMES, WEB_TOOL_NAMES
from .studio_geometry_tools import GeometryTools
from .studio_result_tools import ResultTools
from .studio_workflow_tools import WorkflowTools, parameter_summary
from .studio_model_tools import ModelTools

_NO_PROXY_OPENER = build_opener(ProxyHandler({}))


class StudioAdapter(GeometryTools, ResultTools, WorkflowTools, ModelTools,
                    ComputeTools, shared.SolverMcpAdapter):
    def register_client_workspace(self, root):
        # Native CAD and project computation still pass conversation/session
        # validation, but do not depend on a solver HTTP service being up.
        if getattr(self, '_current_tool', None) in SOLVER_INDEPENDENT_TOOL_NAMES | precision_cad.NAMES:
            return
        record = root/'.mpm-studio/workflow.json'
        state = read_json_resilient(record, {}) if record.exists() else {}
        # MPM2 registers through /solver/v1 in integration_tools. No operation
        # may implicitly reactivate the deleted legacy numerical service.
        if state.get('solver', {}).get('adapter', 'mpm') != 'mpm':
            return

    def __init__(self):
        super().__init__()
        self.metadata = {}
        self.use_particles = False
        self.intent_revision = 0

    def tool_success(self, name):
        """Compatibility hook; successful calls do not grant or exhaust retries."""
        return None

    def task_feedback(self, name, result):
        if not hasattr(self, '_task_feedback'):
            self._task_feedback = TaskFeedback()
        return self._task_feedback.observe(self.metadata.get('agent-session-id'), name, result)

    def tool_failure_result(self, name, args, error):
        """Return the actual error without an inferred retry budget."""
        from tianix_solver_sdk.error_sanitize import (
            sanitize_public_error_payload,
            sanitize_public_error_text,
        )

        clean_msg = sanitize_public_error_text(str(error))
        err_type = type(error).__name__
        if err_type in ('AttributeError', 'NameError', 'UnboundLocalError'):
            err_type = 'RuntimeError'
        result = dict(ok=False, status='tool_error', summary=clean_msg,
                      error=clean_msg, error_type=err_type)
        if name == 'run_native_geometry' and isinstance(error, SyntaxError):
            result.update(
                diagnostic=dict(code='native_script_syntax', line=error.lineno, column=error.offset),
                next_step='按报错行检查完整 Python 脚本的语法与缩进。顶层语句从第 1 列开始，只有代码块内部缩进。修正后提交完整建模脚本。',
            )
        if hasattr(error, 'code'):
            raw_details = getattr(error, 'details', {})
            result.update(code=error.code, details=sanitize_public_error_payload(raw_details, _in_error_context=True))
        if hasattr(error, 'retryable'):
            result['retryable'] = error.retryable
        if (name in integration_tools.ALL_NAMES
                and isinstance(error, integration_tools.SolverIntegrationError)):
            from tianix_solver_sdk.solver_discovery import looks_like_cuda_runtime_missing_text

            err_details = error.details if isinstance(error.details, dict) else {}
            if (
                error.code in {
                    'SERVICE_UNAVAILABLE',
                    'SOLVER_SERVICE_UNAVAILABLE',
                    'CUDA_RUNTIME_MISSING',
                    'CUDA_GPU_UNSUPPORTED',
                    'CUDA_DRIVER_OUTDATED',
                    'CUDA_DRIVER_UNAVAILABLE',
                }
                or err_details.get('error_code') in {
                    'cuda_runtime_missing',
                    'cuda_gpu_unsupported',
                    'cuda_driver_outdated',
                    'cuda_driver_unavailable',
                }
                or looks_like_cuda_runtime_missing_text(str(error))
            ):
                result.update(sanitize_public_error_payload(integration_tools.service_unavailable_context(error)))
                if result.get('code') != 'CUDA_RUNTIME_MISSING':
                    for forbidden_key in ('action_tool', 'action_args', 'download_size_mb', 'shared_cuda_dir'):
                        result.pop(forbidden_key, None)
                    if isinstance(result.get('details'), dict):
                        for forbidden_key in ('action_tool', 'action_args', 'download_size_mb', 'shared_cuda_dir'):
                            result['details'].pop(forbidden_key, None)
        return result

    def workflow(self, route='/read', **body):
        root = shared._project_root()
        session = self.metadata.get('agent-session-id') or (read_json_resilient(root/'conversation.json', {}) or {}).get('sessionId')
        payload = json.dumps(dict(directory=str(root), sessionId=session, **body)).encode()
        url = os.environ.get('MPM_STUDIO_BRIDGE_URL')
        if not url: raise ValueError('请从 PartiCraft 启动受控仿真工具')
        url = normalize_loopback_url(url).rstrip('/')
        request = Request(url+route, data=payload, headers={'Authorization': 'Bearer '+os.environ['MPM_STUDIO_BRIDGE_TOKEN'], 'Content-Type': 'application/json'})
        try:
            with _NO_PROXY_OPENER.open(request, timeout=10) as response: return json.load(response)
        except HTTPError as exc:
            raise ValueError(json.load(exc).get('error', '工作流状态冲突')) from exc

    def invoke(self, name, args):
        if name in WEB_TOOL_NAMES:
            return web_tools.invoke(name, args, shared._project_root(), self.metadata)
        if name in ENVIRONMENT_TOOL_NAMES:
            return environment_tools.invoke(name, args, shared._project_root(), self.metadata)
        if name in precision_cad.NAMES:
            return precision_cad.invoke(shared._project_root(), name, args)
        if name == 'show_discretization':
            return discretization.show(shared._project_root(), args)
        if name in NATIVE_GEOMETRY_TOOL_NAMES | DISCRETIZATION_TOOL_NAMES and precision_cad.independent():
            raise ValueError('当前版本使用 PartiCraft 精确建模接口。请查询 get_precision_cad_capabilities。')
        if name == numeric_expressions.TOOL_NAME:
            return numeric_expressions.evaluate(args)
        from tianix_solver_sdk.distribution import preprocessing_only, unavailable
        if preprocessing_only() and name in ('submit_solver_job', 'submit_job', 'run_simulation', 'run_geometry_simulation'):
            return unavailable()
        if name == 'find_project_conversations':
            return conversation_assets.find(shared._project_root(), self.metadata.get('agent-session-id'),
                                            args.get('query', ''), args.get('limit', 8))
        if name in native_import.NAMES:
            return self.mutate(getattr(self, name), args, editing=True)
        if name in engineering.NAMES:
            return engineering.invoke(shared._project_root(), name, args)
        if name in DISCRETIZATION_TOOL_NAMES:
            root = shared._project_root()
            controlled = bool(os.environ.get('MPM_STUDIO_BRIDGE_URL'))
            if controlled and name in ('create_cartesian_grid', 'fill_geometry_particles', 'get_discretization_task', 'resume_discretization_task'):
                self.intent_revision = self.workflow().get('intentRevision', 0)
            if name in ('create_cartesian_grid', 'fill_geometry_particles'):
                if controlled:
                    state = self.workflow()
                    if state.get('pending'): return self.blocked(state)
                    blocked = self.geometry_checkpoint()
                    if blocked: return blocked
                result = (discretization.create_grid(root, args) if name == 'create_cartesian_grid'
                          else discretization.fill_particles(root, args))
                return self.discretization_checkpoint(result) if controlled else result
            if name == 'get_discretization_task':
                result = discretization.task_result(root, args.get('task_id'), wait_seconds=args.get('wait_seconds', 20))
                return self.discretization_checkpoint(result) if controlled else result
            if name == 'resume_discretization_task':
                if controlled:
                    state = self.workflow()
                    if state.get('pending'): return self.blocked(state)
                    blocked = self.geometry_checkpoint()
                    if blocked: return blocked
                result = discretization.resume_task(root, args)
                return self.discretization_checkpoint(result) if controlled else result
            if name == 'cancel_discretization_task': return discretization.cancel_task(root, args.get('task_id'))
        if name == 'capture_view' and args.get('kind', 'model') == 'model' and native_geometry.task_result(shared._project_root()).get('document'):
            return native_geometry.capture_view(shared._project_root(), presentation=args.get('presentation', 'diagnostic'), filename=args.get('filename'))
        if name == 'capture_view' and args.get('kind') == 'result':
            from .native_results import active
            if active(shared._project_root()):
                result = native_geometry.capture_view(shared._project_root(), presentation=args.get('presentation', 'diagnostic'), filename=args.get('filename'))
                result['summary'] = '已截取当前嵌入视口的真实结果云图。'
                result.setdefault('vision_context', {})['kind'] = 'result'
                return result
            if precision_cad.available():
                dual_cap = precision_cad.capture_dual_phase_result_png(
                    shared._project_root(),
                    presentation=args.get('presentation', 'diagnostic'),
                    filename=args.get('filename'),
                )
                if dual_cap is not None:
                    return dual_cap
        if name in RETIRED_GEOMETRY_TOOLS:
            raise ValueError('旧几何操作已退役；请使用原生几何软件与完整 Python API。已有文件仍保留，可先读取或迁移。')
        if name == 'get_geometry_environment': return native_geometry.environment(shared._project_root())
        if name == 'read_model_receipt':
            from . import model_receipt
            return model_receipt.read(shared._project_root(), args)
        if name == 'get_engineering_context':
            from . import studio_engineering_context
            return studio_engineering_context.read(shared._project_root())
        if name == 'set_motion_preview':
            from . import native_results
            return native_results.control_motion(shared._project_root(), args)
        if name == 'show_motion_preview':
            from . import visual_results, native_results
            root = shared._project_root()
            path, catalog, frame = visual_results.motion_catalog(root, args['appearance_path'])
            result = native_results.show_prepared(root, args, path, catalog, frame, wait=8)
            result['preview_id'] = result.pop('job_id', catalog['job_id'])
            result['motion_kind'] = 'kinematic_visualization'
            return result
        if name == 'import_native_geometry':
            return native_cad_import.launch(shared._project_root(), args, self._import_asset_path)
        if name == 'set_workspace_mode': return native_geometry.set_workspace_mode(shared._project_root(), args.get('mode'))
        if name in ('run_native_geometry', 'get_geometry_task'):
            detail = args.get('detail', 'summary')
            if detail not in ('summary', 'full'):
                raise ValueError('几何回执 detail 应为 summary 或 full。')
            root = shared._project_root()
            result = (native_geometry.run_task(root, args) if name == 'run_native_geometry'
                      else native_geometry.wait_for_task(root, args.get('task_id'), args.get('wait_seconds', 20)))
            projected = native_geometry.agent_result(native_cad_import.enrich_result(root, result), detail, directory=root)
            return native_geometry.attach_task_snapshots(root, projected)
        if name == 'cancel_geometry_task': return native_geometry.cancel_task(shared._project_root(), args.get('task_id'))
        if name in ('run_project_python', 'get_project_python_task', 'cancel_project_python_task'):
            root = shared._project_root()
            session_id = project_python.studio_session(root, self.metadata)
            if 'session_id' in args or 'registered_revision' in args:
                raise ValueError('Unexpected session_id')
            if name == 'cancel_project_python_task':
                return project_python.cancel_task(root, args.get('task_id'), session_id=session_id)
            if name == 'run_project_python':
                result = project_python.run_task(root, args, session_id=session_id)
            else:
                result = project_python.task_result(root, **args, session_id=session_id)
            if (self.metadata.get('python-wait-owner') and args.get('follow_up')
                    and 'intent_revision' not in result):
                # An idempotency replay did not register the current instruction.
                result['continuation_claimed'] = False
                return result
            return project_python.observe_follow_up(root, result, self.metadata)
        if name == 'plot_result_curve':
            return self.plot_result_curve(args)
        state = self.workflow()
        self.intent_revision = state.get('intentRevision', 0)
        if state.get('solver', {}).get('adapter', 'mpm') == 'mpm' and name in integration_tools.ALL_NAMES:
            return self.public_solver_invoke(name, args, state)
        if name == 'capture_view': return self.capture_view(args)
        if name == 'export_result_video': return self.export_result_video(args)
        if name == 'cancel_result_export': return self.cancel_result_export(args)
        if name == 'get_result_export': return self.get_result_export(args)
        if name == 'get_solver_capabilities': return self.solver_capabilities(state)
        if name == 'create_cad_feature_graph':
            if state.get('pending'): return self.blocked(state)
            return self.mutate(self.create_cad_feature_graph, args, editing=True)
        if name == 'edit_cad_feature_graph':
            if state.get('pending'): return self.blocked(state)
            return self.mutate(self.edit_cad_feature_graph, args, editing=True)
        if name == 'load_cad_feature_graph':
            return self.load_cad_feature_graph(args)
        if name == 'select_cad_topology':
            return self.select_cad_topology(args)
        native = state.get('solver', {}).get('adapter', 'mpm') != 'mpm'
        if native and name not in ('get_workflow', 'request_decision', 'interpret_user_request'):
            if name in ('create_abaqus_input', 'create_fem_model', 'edit_abaqus_input', 'submit_job'):
                _, blocked = self.require_simulation_geometry(shared._project_root())
                if blocked:
                    return blocked
            return self.native_invoke(name, args, state)
        if name == 'get_material_schema': return self.get_material_schema(args)
        if name == 'create_fem_model': raise ValueError('当前选择的是物质点求解器；请先在输入框下方选择已配置的有限元软件')
        if name == 'cancel_job':
            job_id = self._resolve_handle('current', 'job_id', '计算任务')
            self.client._request('POST', f'/v1/jobs/{job_id}/cancel', body=b'{}')
            return dict(ok=True, summary='已请求取消当前计算。')
        if name == 'get_workflow':
            root = shared._project_root()
            assets = [str(item.relative_to(root)) for folder in ('models', 'inputs', 'scripts', 'reports')
                      if (root/folder).is_dir() for item in (root/folder).iterdir()
                      if item.is_file() and item.suffix.lower() in ('.obj','.stl','.ply','.step','.stp','.iges','.igs','.brep','.msh','.inp','.npz','.yaml','.py','.md','.json','.csv')]
            messages = request_intent.human_requests(self._session_id(root), state)
            return dict(ok=True, summary='已读取当前工作流。', project_assets=assets,
                        related_conversation_lookup='find_project_conversations：按真实对话标题查找同项目的已发布模型，不能从相似文件名推断来源。',
                        distribution=dict(edition='preprocessing' if preprocessing_only() else 'full',
                                          submission_available=not preprocessing_only()),
                        user_requests=messages[-8:], request_evidence=request_intent.evidence_context(messages, state),
                        request_intent=self.user_intent(state), **state)
        if name == 'interpret_user_request':
            # Parallel Agent calls may already have displayed a question.
            # Recording evidence neither answers nor bypasses that question.
            return self.interpret_user_request(args, state)
        if name == 'set_result_view': return self.set_result_view(args, state)
        if name == 'get_region':
            region = self.resolve_region(args.get('region_id'))
            return dict(ok=True, summary='已读取当前引用区域。', **{k:v for k,v in region.items() if k not in ('face_ids', 'workspace_id')}, face_count=len(region['face_ids']))
        if name in ('get_results', 'get_job_status', 'download_result'):
            result = getattr(self, name)(args)
            ledger = shared._project_root()/'reports/parameters.json'
            if name == 'get_results' and ledger.is_file(): result['parameter_ledger'] = json.loads(ledger.read_text(encoding='utf8'))
            return result
        if state.get('pending'): return self.blocked(state)
        if name == 'request_decision':
            messages = request_intent.human_requests(self._session_id(shared._project_root()), state)
            subject = dict(kind='clarification', topic=args.get('topic') or args['title'],
                           context=self.decision_subject(dict(geometry=self.geometry_subject(state),
                                                              validation=self.subject(state, 'physics')),
                                                         self.user_intent(state, messages)))
            return self.checkpoint(args['stage'], args['title'], args['description'], args['options'],
                                   True, subject_override=subject, user_messages=messages) or dict(ok=True, summary='该问题已确认，条件未变，无需重复询问。')
        if name == 'prepare_particles':
            blocked = self.checkpoint('geometry', '请确认当前几何模型', '请在右侧检查形状、尺寸和需要处理的区域。')
            if blocked: return blocked
            result = self.mutate(self.prepare_particles, args)
            return self.checkpoint('particles', '请检查粒子离散密度', result['summary'], [
                dict(label='保持当前密度', description='使用当前粒子继续配置物理条件。', action='continue'),
                dict(label='进一步加密', description='减小粒子间距，更新预览后再次检查。', action='revise'),
                dict(label='自定义局部密度', description='在输入框中说明需要加密的位置与程度。', action='revise'),
            ]) or result
        if name in ('run_simulation', 'submit_job'):
            if name == 'run_simulation':
                current = shared._project_root()/'inputs/current-model.yaml'
                if not current.is_file() or current.read_text(encoding='utf8') != args.get('input_yaml'):
                    result = self.mutate(self.create_model, args, editing=not bool(state.get('particleSetId')))
                    blocked = self.checkpoint('geometry', '请确认当前几何模型', '右侧模型已更新，请检查尺寸与材料区域。')
                    if blocked: return blocked
            blocked = self.checkpoint('geometry', '请确认当前几何模型', '确认后生成粒子预览。')
            if blocked: return blocked
            state = self.workflow()
            if state['mode'] == 'guided' and state['approvals'].get('particles') != self.subject(state, 'particles'):
                if not state.get('particleSetId'): return self.invoke('prepare_particles', {})
                blocked = self.checkpoint('particles', '请检查粒子离散密度', '可保持当前密度，也可输入希望加密的范围。')
                if blocked: return blocked
            ledger_path = shared._project_root()/'reports/parameters.json'
            ledger = json.loads(ledger_path.read_text(encoding='utf8')) if ledger_path.is_file() else {}
            blocked = self.checkpoint('physics', '请确认物理条件并开始计算', '材料、约束、载荷和时间设置已完成。\n'+parameter_summary(ledger))
            if blocked: return blocked
            result = self.mutate(super().submit_job, {**args, 'validation_id': 'current', 'wait_seconds': 0})
            result['parameter_ledger'] = ledger
            return result
        if name == 'run_geometry_simulation':
            return dict(ok=False, summary='请分步调用 import_geometry、prepare_particles、create_model 和 submit_job；通用曲面粒子化已可用，不能省略材料和边界条件。')
        if name not in ('create_model', 'import_geometry', 'create_heightfield_solid', 'transform_geometry', 'run_project_script', 'create_region', 'show_region', 'set_surface_boundary'):
            raise ValueError('不支持的操作')
        result = self.mutate(getattr(self, name), args, editing=name in ('import_geometry', 'create_heightfield_solid', 'transform_geometry', 'run_project_script') or name == 'create_model' and not bool(state.get('particleSetId')))
        return result
