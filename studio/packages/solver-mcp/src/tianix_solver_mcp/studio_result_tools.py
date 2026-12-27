"""Result display, capture, export and plot registration tools."""
from __future__ import annotations

import json
import base64
from pathlib import Path
import time
from . import server as shared
from .curve_plot import plot_result_curve
from . import integration_tools
from . import engineering


def view_guard(adapter, root, state, job_id):
    """A delayed owned view request may publish only in its original conversation."""
    from . import native_results, result_sources

    public = integration_tools._load(root)
    if job_id == 'current':
        job_id = public.get('job_id')
    if job_id not in (public.get('jobs') or {}):
        return None
    workspace = public.get('workspace_id')
    reference = result_sources.selected(root)
    remembered = dict(state.get('nativeResultView') or {})
    intent = state.get('intentRevision')

    def verify():
        if shared._project_root().resolve() != root.resolve():
            raise ValueError('当前对话已切换，未发布迟到的结果。')
        current = adapter.workflow('/read')
        ledger = integration_tools._load(root)
        if (current.get('intentRevision') != intent or (current.get('nativeResultView') or {}) != remembered
                or ledger.get('workspace_id') != workspace or job_id not in (ledger.get('jobs') or {})
                or ledger.get('job_id') != public.get('job_id') or result_sources.selected(root) != reference):
            raise ValueError('工作区、作业或视图已切换，未发布迟到的结果。')
        live = native_results.view_state(root) or {}
        if live.get('pending') or (live.get('export') or {}).get('busy'):
            raise ValueError('当前视图正在加载或导出，未替换选择。')

    return verify


def _extract_cad_doc_revision(doc_obj: object) -> int | None:
    if not isinstance(doc_obj, dict):
        return None
    for rev_key in ('head', 'revision', 'current_revision', 'latest_revision'):
        rev_val = doc_obj.get(rev_key)
        if isinstance(rev_val, int) and not isinstance(rev_val, bool):
            return rev_val
    revs = doc_obj.get('revisions')
    if isinstance(revs, dict) and revs:
        numeric_keys = [int(k) for k in revs if isinstance(k, str) and k.isdigit()]
        if numeric_keys:
            return max(numeric_keys)
        return len(revs)
    if isinstance(revs, list) and revs:
        return len(revs)
    return None


def _validation_preview_is_stale(
    root_path: Path,
    validation_id: str,
    *,
    solver_state: dict,
    cad_docs: dict[str, dict],
    active_cad_revision: int | None,
) -> bool:
    from tianix_solver_sdk.workspace import read_json_resilient

    def _cad_doc_is_stale(doc_id: object, recorded_rev: object) -> bool:
        if not (isinstance(recorded_rev, int) and not isinstance(recorded_rev, bool)):
            return False
        if isinstance(doc_id, str) and doc_id in cad_docs:
            cur_rev = _extract_cad_doc_revision(cad_docs[doc_id])
            if cur_rev is not None and cur_rev != recorded_rev:
                return True
        elif active_cad_revision is not None and active_cad_revision != recorded_rev:
            return True
        return False

    # 1. Check engineering validation geometry binding (.particraft/engineering/validations/<vid>.json)
    eng_val: dict = {}
    try:
        safe_vid = engineering._identifier(validation_id)
        eng_val = engineering._read(engineering._base(root_path) / 'validations' / f'{safe_vid}.json')
    except Exception:
        eng_val = {}

    if isinstance(eng_val, dict) and eng_val:
        if eng_val.get('provenance') == 'imported_solver_case' and not eng_val.get('geometry'):
            return False
        if isinstance(eng_val.get('cad_source'), dict):
            cs = eng_val['cad_source']
            if _cad_doc_is_stale(cs.get('document_id'), cs.get('revision')):
                return True
        geom_sources = eng_val.get('geometry')
        if isinstance(geom_sources, list) and len(geom_sources) > 0:
            try:
                cur_doc = engineering._document(root_path)
                if not engineering.validation_geometry_is_current(root_path, validation_id, cur_doc):
                    return True
            except Exception:
                return True
            for src in geom_sources:
                if not isinstance(src, dict):
                    continue
                src_doc_id = src.get('document_uid') or src.get('document')
                for rev_field in ('revision', 'document_revision', 'head'):
                    if _cad_doc_is_stale(src_doc_id, src.get(rev_field)):
                        return True
                frozen_doc_path = src.get('frozen_document_path')
                if isinstance(frozen_doc_path, str) and frozen_doc_path.strip():
                    fp = Path(frozen_doc_path)
                    full_fp = fp if fp.is_absolute() else (root_path / fp)
                    if full_fp.is_file():
                        frozen_doc = read_json_resilient(full_fp, {})
                        if isinstance(frozen_doc, dict):
                            f_doc_id = frozen_doc.get('document_id') or src_doc_id
                            if _cad_doc_is_stale(f_doc_id, frozen_doc.get('head') or frozen_doc.get('revision')):
                                return True

    # 2. Check solver integration validation record (cad_source & CAD asset export receipts)
    val_rec = (solver_state.get('validations') or {}).get(validation_id)
    if isinstance(val_rec, dict):
        cad_src = val_rec.get('cad_source')
        if isinstance(cad_src, dict):
            if _cad_doc_is_stale(cad_src.get('document_id'), cad_src.get('revision')):
                return True
        frozen_assets = ((val_rec.get('frozen_input') or {}).get('assets') or [])
        asset_sources = solver_state.get('asset_sources') if isinstance(solver_state.get('asset_sources'), dict) else {}
        if isinstance(frozen_assets, list) and asset_sources:
            for asset_item in frozen_assets:
                if not isinstance(asset_item, dict):
                    continue
                aid = asset_item.get('artifact_id')
                asrc = asset_sources.get(aid) if isinstance(aid, str) else None
                apath = asrc.get('path') if isinstance(asrc, dict) else None
                if not isinstance(apath, str) or not apath.strip():
                    continue
                p_obj = Path(apath)
                full_ap = p_obj if p_obj.is_absolute() else (root_path / p_obj)
                rec_path = full_ap.parent / 'receipt.json'
                if rec_path.is_file():
                    rec_data = read_json_resilient(rec_path, {})
                    res_src = ((rec_data.get('result') or {}).get('source') or {}) if isinstance(rec_data, dict) else {}
                    if isinstance(res_src, dict) and res_src.get('provider') == 'particraft':
                        if _cad_doc_is_stale(res_src.get('document_id'), res_src.get('revision')):
                            return True

    return False


def discretization_preview_status(
    root,
    *,
    workflow_state: dict | None = None,
    view: dict | None = None,
    native_revision: int | None = None,
) -> dict:
    """Read authoritative discretization preview status from session workflow and solver integration state."""
    from pathlib import Path
    from particraft_preprocessing import preview_cache
    from tianix_solver_sdk.workspace import read_json_resilient

    root_path = Path(root).resolve()
    wf = workflow_state if isinstance(workflow_state, dict) else read_json_resilient(
        root_path / '.mpm-studio' / 'workflow.json', {}
    )
    if not isinstance(wf, dict):
        wf = {}
    solver_state = read_json_resilient(root_path / '.solver-integration' / 'state.json', {})
    if not isinstance(solver_state, dict):
        solver_state = {}

    active_cad_revision: int | None = None
    cad_docs: dict[str, dict] = {}
    cad_ws = root_path / '.particraft' / 'cad' / 'workspace-v1.json'
    if cad_ws.is_file():
        cad_state = read_json_resilient(cad_ws, {})
        docs = cad_state.get('documents') if isinstance(cad_state, dict) else None
        if isinstance(docs, dict) and docs:
            cad_docs = {str(k): v for k, v in docs.items() if isinstance(k, str) and isinstance(v, dict)}
            chosen = None
            geom_id = (view or {}).get('geometryId') if isinstance(view, dict) else None
            for cand_id in (geom_id, cad_state.get('active_document_id'), wf.get('geometryId')):
                if isinstance(cand_id, str) and cand_id in cad_docs:
                    chosen = cad_docs[cand_id]
                    break
            if chosen is None and cad_docs:
                chosen = list(cad_docs.values())[-1]
            active_cad_revision = _extract_cad_doc_revision(chosen)
    if active_cad_revision is None and isinstance(native_revision, int) and not isinstance(native_revision, bool):
        active_cad_revision = native_revision

    cand_vid: str | None = None
    raw_vid = solver_state.get('validation_id')
    if isinstance(raw_vid, str) and raw_vid.strip():
        cand_vid = raw_vid.strip()
    elif 'last_validation' not in solver_state:
        wf_vid = wf.get('validationId') or wf.get('validation_id')
        if isinstance(wf_vid, str) and wf_vid.strip():
            cand_vid = wf_vid.strip()

    validation_id: str | None = cand_vid
    generated = False
    stale = False
    stale_validation_id: str | None = None
    if cand_vid:
        receipt_path = preview_cache.receipt_path(root_path, cand_vid)
        if receipt_path.is_file():
            receipt = read_json_resilient(receipt_path, {})
            if isinstance(receipt, dict) and receipt.get('ok') is not False and not receipt.get('error'):
                manifest_rel = receipt.get('manifest_path')
                if isinstance(manifest_rel, str) and manifest_rel.strip():
                    mp = Path(manifest_rel)
                    full_mp = mp if mp.is_absolute() else (root_path / mp)
                    if full_mp.is_file():
                        generated = True
                elif receipt.get('deferred') and receipt.get('layers'):
                    generated = True
        if generated and _validation_preview_is_stale(
            root_path,
            cand_vid,
            solver_state=solver_state,
            cad_docs=cad_docs,
            active_cad_revision=active_cad_revision,
        ):
            generated = False
            stale = True
            stale_validation_id = cand_vid
            validation_id = None

    if not generated and not stale and 'last_validation' not in solver_state:
        for wf_key in ('discretization', 'inputPreview', 'input_preview'):
            blk = wf.get(wf_key)
            if isinstance(blk, dict) and blk.get('ok') is not False and not blk.get('error'):
                manifest_rel = blk.get('manifestPath') or blk.get('manifest_path')
                if isinstance(manifest_rel, str) and manifest_rel.strip():
                    mp = Path(manifest_rel)
                    full_mp = mp if mp.is_absolute() else (root_path / mp)
                    if full_mp.is_file():
                        generated = True
                        break

    status = {
        'generated': bool(generated),
        'validation_id': validation_id,
        'active_cad_revision': active_cad_revision,
    }
    if stale:
        status['stale'] = True
        status['stale_validation_id'] = stale_validation_id
    return status


class ResultTools:
    def set_result_view(self, args, workflow_state=None):
        from . import result_sources
        root = shared._project_root()
        public = integration_tools._load(root)
        view = (workflow_state or {}).get('nativeResultView') or {}
        reference = result_sources.selected(root)
        job_id = view.get('jobId') or public.get('job_id') or reference
        if job_id:
            context = dict(job_id=job_id)
            if reference == job_id or view.get('readOnly'):
                # An already selected frozen source keeps its original workspace,
                # even when an unrelated owned ledger contains the same job ID.
                context['manifest_path'] = str(result_sources._path(root, job_id).with_suffix('.manifest.json'))
            owned = job_id in (public.get('jobs') or {}) and 'manifest_path' not in context
            guard = None
            if owned:
                context['nativeResultView'] = view
                if 'manifest_revision' in args or (view.get('manifestRevision') and (args.get('field') or args.get('layers'))):
                    guard = view_guard(self, root, workflow_state or {}, job_id)
            elif view.get('manifestRevision'):
                context['manifest_revision'] = view['manifestRevision']
            return integration_tools.set_result_view(root, args, context, self, view_guard=guard)
        if 'manifest_revision' in args:
            raise ValueError('当前对话没有可核对该清单版本的公开作业。')
        from urllib.parse import quote
        job_id = self._resolve_handle('current', 'job_id', '结果')
        phase = str(args.get('phase', 'all'))
        manifest = json.loads(self.client._request('GET', f'/v1/jobs/{job_id}/results?phase={quote(phase)}')[1])
        fields = {field['key'] for field in manifest.get('fields', [])}
        if args['field'] not in fields:
            raise ValueError('当前结果没有该物理量。可用字段：'+', '.join(sorted(fields)))
        if phase != 'all' and phase not in manifest.get('phases', []): raise ValueError('当前结果没有该材料')
        count = len(manifest.get('frames', []))
        frame = args.get('frame', 'last')
        frame = 0 if frame == 'first' else count-1 if frame == 'last' else frame
        if type(frame) is not int or not 0 <= frame < count: raise ValueError('该时间帧不存在')
        return self.publish_result_view(dict(jobId=job_id, backend='mpm', field=args['field'], phase=phase, frame=frame))

    def publish_result_view(self, command):
        state = self.workflow('/show-result', command=command)
        revision = state['resultView']['revision']
        deadline = time.monotonic()+4
        while time.monotonic() < deadline:
            receipt = self.workflow().get('resultViewReceipt') or {}
            if receipt.get('revision') == revision:
                if receipt['status'] == 'failed': raise ValueError(receipt.get('error', '结果视图加载失败'))
                return dict(ok=True, status='displayed', summary='右侧已切换到请求的云图和时间帧。', view=command)
            time.sleep(.2)
        return dict(ok=True, status='pending', summary='显示指令已保存，正在等待当前对话右侧读取。尚未收到界面显示回执。', view=command)

    def capture_view(self, args):
        from . import image_delivery
        presentation = image_delivery.presentation(args.get('presentation'))
        kind = str(args.get('kind') or '')
        if kind not in ('model', 'result'):
            raise ValueError('视觉检查类型必须是 model 或 result')
        state = self.workflow()
        expected_geometry_ids: set[str] = set()
        if isinstance(state.get('geometryId'), str) and state.get('geometryId'):
            expected_geometry_ids.add(state['geometryId'])
        if kind == 'model':
            try:
                cad_ws = shared._project_root() / '.particraft' / 'cad' / 'workspace-v1.json'
                if cad_ws.is_file():
                    cad_state = json.loads(cad_ws.read_text(encoding='utf-8'))
                    docs = cad_state.get('documents') if isinstance(cad_state, dict) else None
                    if isinstance(docs, dict):
                        expected_geometry_ids.update(str(doc_id) for doc_id in docs if doc_id)
            except Exception:
                pass
        if kind == 'model' and not expected_geometry_ids:
            raise ValueError('当前对话没有可检查的几何模型')
        capture = self.workflow('/capture-view', kind=kind)
        image = capture.get('data')
        if not isinstance(image, str) or not image:
            raise ValueError('右侧 Viewer 没有返回图片')
        view = capture.get('view') if isinstance(capture.get('view'), dict) else {}
        if view.get('kind') != kind:
            raise ValueError('右侧 Viewer 当前没有加载请求的视图')
        if kind == 'model' and view.get('geometryId') not in expected_geometry_ids:
            raise ValueError('右侧几何不属于当前对话，已拒绝视觉检查')
        if kind == 'result':
            expected = state.get('resultView') or {}
            if not view.get('jobId'):
                raise ValueError('右侧结果尚未绑定计算作业')
            # The bridge only captures a rendered view. Recheck the command
            # identity here so a user changing frame/field during capture
            # cannot attach an image to stale numerical metadata.
            checks = {
                'jobId': expected.get('jobId'),
                'field': expected.get('field'),
                'phase': expected.get('phase'),
                'frame': str(expected.get('frame')) if expected.get('frame') is not None else None,
            }
            for key, expected_value in checks.items():
                if expected_value is not None and str(view.get(key, '')) != str(expected_value):
                    raise ValueError('右侧结果在视觉检查期间发生变化，请等待当前帧显示后重试')
        details = dict(kind=kind, width=capture.get('width'), height=capture.get('height'), view=view)
        if kind == 'model':
            details['discretization_preview'] = discretization_preview_status(
                shared._project_root(),
                workflow_state=state,
                view=view,
            )
        return {
            'ok': True,
            'summary': ('已截取当前几何 Viewer，图片已附加给视觉模型。' if kind == 'model'
                        else '已截取当前结果云图，图片已附加给视觉模型。'),
            'vision_context': details,
            **image_delivery.capture_result(shared._project_root(), base64.b64decode(image),
                purpose=presentation, filename=args.get('filename'), result_view=kind == 'result',
                mime=str(capture.get('mimeType') or 'image/png')),
        }

    def export_result_video(self, args):
        from pathlib import Path
        from .native_results import active
        wait = args.get('wait_seconds', 30)
        if isinstance(wait, bool) or not isinstance(wait, (int, float)) or not 0 <= wait <= 30:
            raise ValueError('查询等待时间应在0至30秒之间。')
        if active(shared._project_root()):
            from .native_results import export_video
            return export_video(shared._project_root(), args)
        job_id = self._resolve_handle('current', 'job_id', '结果')
        results = self.get_results({'job_id': 'current'})
        if not isinstance(results.get('frame_count'), int) or results['frame_count'] < 2:
            raise ValueError('当前结果尚未完成或没有足够的时间帧，暂时不能导出动画')
        state = self.workflow()
        selected = state.get('resultView') or {}
        fmt = str(args.get('format') or '').lower()
        speed = float(args.get('speed', 1))
        if fmt not in ('webm', 'mp4', 'gif'):
            raise ValueError('导出格式必须是 webm、mp4 或 gif')
        if not 0.1 <= speed <= 10:
            raise ValueError('播放速度必须在 0.1 到 10 倍之间')
        resolution = str(args.get('resolution') or 'source').lower()
        if resolution not in ('source', '1080', '720', '480'):
            raise ValueError('导出分辨率必须是 source、1080、720 或 480')
        command = self.workflow('/export-result', jobId=job_id,
                                backend='compute' if state.get('solver', {}).get('adapter') != 'mpm' else 'mpm',
                                phase=str(selected.get('phase') or 'all'), format=fmt, speed=speed,
                                resolution=resolution,
                                filename=str(args.get('filename') or '结果动画'))
        revision = command['resultExport']['revision']
        from .native_results import register_export, export_status
        request_id = 'workflow-' + str(revision)
        register_export(shared._project_root(), request_id, backend='workflow', job_id=job_id,
                        revision=revision, file=str(Path('reports') / command['resultExport']['filename']).replace('\\', '/'),
                        format=fmt, speed=speed, resolution=resolution)
        return export_status(shared._project_root(), request_id, wait, self.workflow)

    def cancel_result_export(self, args):
        from .native_results import cancel_export
        return cancel_export(shared._project_root(), args)

    def get_result_export(self, args):
        from .native_results import export_status
        return export_status(shared._project_root(), args.get('request_id'), args.get('wait_seconds', 0), self.workflow)

    def plot_result_curve(self, args):
        root = shared._project_root()
        result = plot_result_curve(root, args)
        if result.get('ok') and result.get('file'):
            source = (root / str(result.get('source') or args.get('source') or '')).resolve()
            state = integration_tools._load(root)
            sources = [job_id for job_id in state.get('jobs', {})
                       if source.is_relative_to((root / 'results' / job_id).resolve())]
            registration = dict(path=result['file'], label=args.get('title') or Path(result['file']).stem, category='曲线')
            if len(sources) == 1:
                registration['job_id'] = sources[0]
            try:
                registered = engineering.register_artifact(root, registration)
                result['engineering_artifact'] = dict(artifact_id=registered['artifact_id'], job_id=registration.get('job_id'))
            except (OSError, ValueError, RuntimeError) as error:
                result['engineering_registration'] = dict(ok=False, error=str(error))
        return result
