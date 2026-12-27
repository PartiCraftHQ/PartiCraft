from contextlib import contextmanager
import copy
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import threading
import time
from uuid import uuid4

from tianix_adapter_sdk import Installation, PROTOCOL_VERSION
from tianix_adapter_sdk.job_query import date_interval, timestamp
from tianix_fem import document_diff, document_summary, edit_document, parse_document, render_deck
from .process import run_vendor, Cancelled, launch_configuration
from .registry import load_adapters

import errno

_STORE_PATH_LOCKS_GUARD = threading.Lock()
_STORE_PATH_LOCKS: dict[str, threading.RLock] = {}
_STORE_RETRY_DELAYS_S = (0.005, 0.01, 0.015, 0.025, 0.04, 0.06, 0.08, 0.11, 0.15, 0.20, 0.25, 0.25)


def _store_path_lock(file_path) -> threading.RLock:
    raw = os.fspath(file_path)
    if raw.startswith('\\\\?\\UNC\\'):
        raw = '\\\\' + raw[8:]
    elif raw.startswith('\\\\?\\'):
        raw = raw[4:]
    key = os.path.normcase(os.path.abspath(raw))
    with _STORE_PATH_LOCKS_GUARD:
        lock = _STORE_PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _STORE_PATH_LOCKS[key] = lock
        return lock


def _is_transient_store_io(exc: BaseException) -> bool:
    if isinstance(exc, PermissionError):
        return True
    if isinstance(exc, OSError):
        winerr = getattr(exc, 'winerror', None)
        if winerr in (5, 32, 33):
            return True
        err = getattr(exc, 'errno', None)
        if err in (errno.EACCES, errno.EBUSY, errno.EPERM):
            return True
    return False


def stamp(): return datetime.now(timezone.utc).isoformat()


def read(file, default=None):
    target = Path(file)
    lock = _store_path_lock(target)
    max_retries = len(_STORE_RETRY_DELAYS_S)
    with lock:
        for attempt in range(max_retries + 1):
            try:
                raw = target.read_text(encoding='utf8')
                return json.loads(raw)
            except FileNotFoundError:
                return copy.deepcopy(default) if default is not None else None
            except OSError as exc:
                if _is_transient_store_io(exc) and attempt < max_retries:
                    time.sleep(_STORE_RETRY_DELAYS_S[attempt])
                    continue
                return copy.deepcopy(default) if default is not None else None
            except (UnicodeDecodeError, json.JSONDecodeError):
                if attempt < 3:
                    time.sleep(_STORE_RETRY_DELAYS_S[attempt])
                    continue
                if default is None:
                    return None
                try:
                    corrupt = target.with_name(f"{target.name}.corrupt-{int(time.time())}")
                    os.replace(target, corrupt)
                except OSError:
                    pass
                return copy.deepcopy(default)
    return copy.deepcopy(default) if default is not None else None


def write(file, value):
    target = Path(file)
    lock = _store_path_lock(target)
    max_retries = len(_STORE_RETRY_DELAYS_S)
    with lock:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f"{target.name}.{os.getpid()}.{uuid4().hex[:12]}.tmp")
        try:
            temporary.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False), encoding='utf8')
            for attempt in range(max_retries + 1):
                try:
                    os.replace(temporary, target)
                    return
                except OSError as exc:
                    if not _is_transient_store_io(exc) or attempt >= max_retries:
                        raise
                    time.sleep(_STORE_RETRY_DELAYS_S[attempt])
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def _safe_is_relative_to(child_raw, parent_raw) -> bool:
    try:
        return Path(child_raw).resolve().is_relative_to(Path(parent_raw).resolve())
    except (OSError, ValueError, TypeError):
        try:
            return Path(child_raw).is_relative_to(Path(parent_raw))
        except (OSError, ValueError, TypeError):
            return False

def files_under(directory):
    """Return owned regular files with stable POSIX-relative names."""
    root=Path(directory).resolve()
    return {
        str(path.relative_to(root)).replace('\\','/'): path
        for path in root.rglob('*')
        if path.is_file()
    }


def _preflight_diagnostics(directory):
    """Collect actionable vendor diagnostics without exposing the whole deck."""
    root = Path(directory).resolve()
    names = ('model.dat', 'model.msg', 'model.sta', 'datacheck.log', 'solver.log')
    files = [name for name in names if (root / name).is_file()]
    snippets = []
    locations = []
    location_pattern = re.compile(r'(?:(?P<file>[A-Za-z0-9_.\\/-]+\.(?:inp|inc|dat|msg|sta))\s*[:;,]?\s*)?(?:line\s+|行\s*)(?P<line>\d+)', re.IGNORECASE)
    markers = ('error', 'warning', '***')
    for name in files:
        path = root / name
        try:
            lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            continue
        matches = [line.strip() for line in lines if any(marker in line.lower() for marker in markers)]
        # Keep the latest vendor messages; Abaqus often writes the useful
        # line near the end after a generic process error.
        for line in matches[-40:]:
            if line and line not in snippets:
                snippets.append(f'{name}: {line}')
                match = location_pattern.search(line)
                if match:
                    locations.append({
                        'source': match.group('file') or 'model.inp',
                        'line': int(match.group('line')),
                        'message': f'{name}: {line}',
                    })
    joined = '\n'.join(snippets[-80:])
    lowered = joined.lower()
    if any(token in lowered for token in ('license', 'token', 'flexnet')):
        category = 'license_or_environment'
    elif any(token in lowered for token in ('keyword', 'syntax', 'input file', 'line ')):
        category = 'input_deck'
    elif any(token in lowered for token in ('element', 'node', 'mesh', 'section', 'material')):
        category = 'mesh_or_definition'
    elif snippets:
        category = 'solver_diagnostic'
    else:
        category = 'unknown'
    return {'category': category, 'files': files, 'messages': snippets[-80:], 'locations': locations[-80:]}


def _publish_preflight_report(store, workspace, validation_id, directory, status, diagnostics):
    """Write a compact report into the current project for Agent postmortem."""
    relative = f'reports/abaqus-datacheck-{validation_id}.json'
    target = store.asset(workspace, relative)
    archive_relative = f'reports/abaqus-datacheck-{validation_id}'
    archive = store.asset(workspace, archive_relative)
    archive.mkdir(parents=True, exist_ok=True)
    raw_artifacts = []
    for name in diagnostics.get('files', []):
        source = Path(directory) / name
        if not source.is_file():
            continue
        destination = archive / Path(name).name
        try:
            shutil.copy2(source, destination)
        except OSError:
            continue
        raw_artifacts.append(f'{archive_relative}/{destination.name}')
    diagnostics = dict(diagnostics, artifacts=raw_artifacts)
    write(target, {
        'schema_version': 'abaqus-datacheck-report/v1',
        'validation_id': validation_id,
        'status': status,
        'diagnostics': diagnostics,
        'source_directory': '<隔离数据检查目录>',
        'note': '供应商原始文件已复制到当前项目 reports/abaqus-datacheck-<validation>/，Agent 可以直接读取；报告同时摘录错误/警告行和可定位的行号。',
    })
    return relative, raw_artifacts

PROBE_MODEL=dict(schema_version='fem-solid/v1',units='SI',analysis='linear_static',
    mesh=dict(type='box',size=[.1,.02,.02],divisions=[2,1,1]),material=dict(E=2e11,nu=.3),
    constraints=[dict(axis=0,value=0,components=[0,1,2])],loads=[dict(axis=0,value=.1,force=[1,0,0])],
    assumptions=['独立安装验证任务，不是用户仿真输入。'])

class ComputeStore:
    def __init__(self, root, upstream, key, protected=()):
        self.root=Path(root).resolve(); self.root.mkdir(parents=True,exist_ok=True)
        self.protected=[Path(p).resolve() for p in protected]
        self.lock=threading.RLock(); self.slots=threading.BoundedSemaphore(1)
        self.adapters=load_adapters()
        self.cancels={}; self.threads=[]; self.state_versions={}
        self.data=read(self.root/'registry.json',dict(installations={},workspaces={},files={},validations={},jobs={},idempotency={}))
        if not isinstance(self.data, dict):
            self.data=dict(installations={},workspaces={},files={},validations={},jobs={},idempotency={})
        for req_k in ('installations','workspaces','files','validations','jobs','idempotency'):
            if not isinstance(self.data.get(req_k), dict):
                self.data[req_k]={}
        self.discovery=None
        for installation in self.data['installations'].values():
            adapter_name = installation.get('adapter')
            if adapter_name in self.adapters:
                installation['capabilities']=self.adapters[adapter_name].capabilities
            else:
                installation.update(status='unavailable',message='当前版本不包含该求解器适配器，请重新检测')
                continue
            if installation.get('status')=='checking':
                installation.update(status='unverified',message='上次检测被中断，请重新检测')
            exe_raw = installation.get('executable')
            if isinstance(exe_raw, str) and exe_raw.strip():
                exe_path = Path(exe_raw)
                if exe_path.is_absolute() and not exe_path.is_file():
                    installation.update(status='unverified',message='原求解器路径已不存在（可能因覆盖安装或目录变更），请重新检测')
            init_cfg = (installation.get('launch') or {}).get('initialization')
            if isinstance(init_cfg, dict) and isinstance(init_cfg.get('script'), str):
                script_path = Path(init_cfg['script'])
                if script_path.is_absolute() and not script_path.is_file():
                    installation.pop('launch', None)
                    installation.update(status='unverified',message='原初始化脚本路径已不存在，已清理陈旧配置，请重新检测')
        for job in self.data['jobs'].values():
            if job['status'] in ('running','cancel_requested','finalizing'):
                job.update(status='interrupted',message='计算服务已重启，请检查已保存结果后重新提交。',finished_at=stamp())
            elif job['status'] == 'queued':
                job_dir = Path(job.get('directory', ''))
                if not job.get('directory') or not job_dir.is_dir() or job.get('installation_id') not in self.data['installations']:
                    job.update(status='interrupted',message='原排队任务的工作目录或求解器配置已失效，请重新提交。',finished_at=stamp())
        self.save()
        for job in self.data['jobs'].values():
            if job['status'] == 'queued': self._launch(job['job_id'])
    def save(self): write(self.root/'registry.json',self.data)
    def installations(self):
        return list(self.data['installations'].values())
    def installation(self, identity, ready=False):
        item=self.data['installations'].get(identity)
        if not item: raise ValueError('求解器尚未配置')
        if ready and item['status']!='ready': raise ValueError('该求解器尚未通过运行验证，请重新检测')
        return item
    def configure_launch(self, identity, configuration):
        launch = launch_configuration(configuration)
        with self.lock:
            if self.discovery and self.discovery['status'] == 'running':
                raise ValueError('请等待当前安装检测结束后修改启动设置')
            item = self.installation(identity)
            if item.get('launch') == launch:
                return copy.deepcopy(item)
            if launch is None:
                item.pop('launch', None)
            else:
                item['launch'] = launch
            item.update(status='unverified', message='启动设置已保存，请重新检测此安装；新校验与作业将使用此设置。')
            self.save()
            return copy.deepcopy(item)
    def register(self, directory):
        path=Path(directory)
        if not path.is_absolute(): raise ValueError('工作目录必须是绝对路径')
        path=path.resolve()
        if any(path==p or path.is_relative_to(p) for p in self.protected): raise ValueError('不能将产品或求解器目录作为计算工作目录')
        path.mkdir(parents=True,exist_ok=True)
        identity='ws-'+hashlib.sha256(str(path).casefold().encode()).hexdigest()[:24]
        with self.lock:
            if identity not in self.data['workspaces']:
                self.data['workspaces'][identity]=dict(workspace_id=identity,path=str(path)); self.save()
        return self.data['workspaces'][identity]
    def workspace(self, identity):
        if identity not in self.data['workspaces']: raise ValueError('工作目录未注册')
        return Path(self.data['workspaces'][identity]['path'])
    def asset(self, workspace, relative):
        root=self.workspace(workspace).resolve(); target=(root/relative).resolve()
        if not target.is_relative_to(root): raise ValueError('项目资产路径不能越过工作目录')
        return target
    def owned(self, kind, identity, workspace):
        item=self.data[kind].get(identity)
        if not item or item.get('workspace_id')!=workspace: raise ValueError('对象不属于当前工作目录')
        return item
    def state(self, workspace, known_revision=None):
        path=self.asset(workspace,'.tianix-compute/workspace.json')
        with self.lock, _store_path_lock(path):
            stat = None
            for attempt in range(len(_STORE_RETRY_DELAYS_S) + 1):
                try:
                    stat = path.stat()
                    break
                except FileNotFoundError:
                    return {}
                except OSError as exc:
                    if _is_transient_store_io(exc) and attempt < len(_STORE_RETRY_DELAYS_S):
                        time.sleep(_STORE_RETRY_DELAYS_S[attempt])
                        continue
                    return {}
            if stat is None:
                return {}
            signature=(stat.st_mtime_ns,stat.st_size)
            cached=self.state_versions.get(workspace)
            if known_revision and cached and cached[:2]==signature and cached[2]==known_revision:
                return dict(revision=known_revision,unchanged=True)
            state=read(path,{})
            self.state_versions[workspace]=(*signature,state.get('revision'))
            return state if state.get('revision')!=known_revision else dict(revision=known_revision,unchanged=True)
    def update_state(self, workspace, **values):
        path=self.asset(workspace,'.tianix-compute/workspace.json')
        with self.lock:
            state=read(path,{})
            state.update(values,revision=uuid4().hex)
            write(path,state)
        return state
    def upload(self, workspace, model):
        directory=self.workspace(workspace); identity='file-'+uuid4().hex
        if not isinstance(model,dict): raise ValueError('输入必须为 JSON 对象')
        target=self.asset(workspace,f'inputs/{identity}.json'); write(target,model)
        item=dict(file_id=identity,workspace_id=workspace,path=str(target),sha256=hashlib.sha256(target.read_bytes()).hexdigest())
        with self.lock: self.data['files'][identity]=item; self.save()
        return {key:value for key,value in item.items() if key!='path'}
    def _external_assets(self, workspace, source, snapshot_dirs=()):
        refs=source.get('asset_refs', [])
        if refs is None: return []
        if not isinstance(refs, list): raise ValueError('asset_refs 必须是数组')
        result=[]
        for item in refs:
            if isinstance(item, str):
                source_relative=item; target_relative=Path(item.replace('\\','/')).name
            elif isinstance(item, dict):
                source_relative=item.get('source'); target_relative=item.get('path') or (Path(str(source_relative).replace('\\','/')).name if source_relative else '')
            else:
                raise ValueError('每个 asset_ref 都需要 source 和可选 path')
            if not isinstance(source_relative, str) or not source_relative.strip():
                raise ValueError('asset_ref.source 必须是项目内相对路径')
            raw_target=str(target_relative or '').replace('\\','/').strip()
            target=PurePosixPath(raw_target)
            if not raw_target or ':' in raw_target or target.is_absolute() or any(part in {'', '.', '..'} for part in target.parts):
                raise ValueError('asset_ref.path 必须是当前输入目录下的安全相对路径')
            source_path=self.asset(workspace, source_relative.replace('\\','/'))
            if not source_path.is_file():
                resolved_fallback = None
                for snap_root in snapshot_dirs:
                    if not snap_root:
                        continue
                    snap_base = Path(snap_root).resolve()
                    candidate = (snap_base / Path(*target.parts)).resolve()
                    if candidate.is_relative_to(snap_base) and candidate.is_file():
                        resolved_fallback = candidate
                        break
                if resolved_fallback is not None:
                    source_path = resolved_fallback
                elif snapshot_dirs:
                    raise ValueError(f'原外部源文件与运行输入快照资产均已不存在：{source_relative}，请在对话中重新校验后提交')
                else:
                    raise ValueError(f'asset_ref.source 不存在：{source_relative}')
            result.append((str(target), source_path))
        names=[item[0] for item in result]
        if len(names)!=len(set(names)): raise ValueError('asset_refs 不能重复目标路径')
        return result
    def validate(self, workspace, file_id, installation_id, *, _snapshot_dirs=()):
        item=self.installation(installation_id,ready=True)
        file=self.owned('files',file_id,workspace); content=Path(file['path']).read_bytes()
        if hashlib.sha256(content).hexdigest()!=file['sha256']: raise ValueError('输入已修改，请重新上传校验')
        source=json.loads(content)
        external_assets=self._external_assets(workspace, source, snapshot_dirs=_snapshot_dirs)
        if external_assets and item['adapter'] != 'abaqus':
            raise ValueError('当前求解器适配器不支持开放式外部输入资产')
        identity='validation-'+uuid4().hex
        directory=self.asset(workspace,'inputs/'+identity); directory.mkdir(parents=True)
        adapter_source=dict(source)
        if external_assets: adapter_source['_asset_files']=external_assets
        model=self.adapters[item['adapter']].prepare(adapter_source,directory)
        record=dict(validation_id=identity,workspace_id=workspace,installation_id=installation_id,
                    installation=copy.deepcopy(item),file_id=file_id,path=str(directory),
                    node_count=len(model['nodes']),element_count=len(model['elements']),created_at=stamp())
        if source.get('revision_of'):
            record['revision_of'] = source['revision_of']
        if source.get('purpose') == 'geometry-preview':
            record['geometry_only'] = True
        if model.get('deck_summary'):
            record['prepared']=model['deck_summary']
        record['input_hashes']={relative:hashlib.sha256(path.read_bytes()).hexdigest()
                               for relative,path in files_under(directory).items()}
        with self.lock: self.data['validations'][identity]=record; self.save()
        self.update_state(workspace,validation_id=identity,geometry_id=identity,geometry=dict(geometry=model['geometry']),
                          geometry_only=bool(record.get('geometry_only')), job_id=None)
        return {**{k:v for k,v in record.items() if k not in ('path','input_hashes')}, 'parameters':source}
    def preflight(self, workspace, validation_id):
        """Ask the selected native solver to data-check a prepared input.

        The validation directory is immutable.  A private copy is used for the
        vendor check so generated .dat/.msg/.odb files cannot alter the input
        snapshot that a later submission will use.
        """
        record = self.owned('validations', validation_id, workspace)
        installation = self.installation(record['installation_id'], ready=True)
        adapter = self.adapters.get(installation['adapter'])
        if adapter is None or not hasattr(adapter, 'preflight'):
            raise ValueError('当前求解器适配器尚未提供输入文件数据检查')
        # A failed vendor check is tied to an immutable validation snapshot.
        # Refusing to invoke the same executable again prevents an Agent from
        # burning licenses while repeating an unchanged failure.  Creating a
        # new edited validation (even a deliberate user-approved revision)
        # clears this gate and is the explicit path to another check.
        last = record.get('last_preflight') or {}
        if last.get('status') == 'failed':
            return dict(status='failed', message='同一份 Abaqus 输入上一次数据检查已失败，未重复调用求解器；请先根据诊断编辑并重新校验。',
                        diagnostics=last.get('diagnostics') or last.get('message'), validation_id=validation_id,
                        installation=installation['label'], retry_blocked=True,
                        diagnostic_report=last.get('diagnostic_report'),
                        diagnostic_summary=last.get('diagnostic_summary'),
                        artifacts=last.get('artifacts', []))
        check_id = 'preflight-' + uuid4().hex
        directory = self.asset(workspace, f'.tianix-compute/{check_id}')
        directory.mkdir(parents=True)
        source_directory = Path(record['path'])
        for relative, source in files_under(source_directory).items():
            target = directory / Path(relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        cancel = threading.Event(); self.cancels[check_id] = cancel
        acquired = False
        started = time.monotonic()
        try:
            acquired = self.slots.acquire(timeout=180)
            if not acquired: raise ValueError('当前求解器正在执行另一个任务，请稍后再检查输入')
            install = Installation(**{k: record['installation'][k] for k in Installation.__dataclass_fields__})
            result = adapter.preflight(install, directory,
                lambda argv, work, log, timeout: run_vendor(argv, work, log, timeout, cancel,
                    initialization=(record['installation'].get('launch') or {}).get('initialization')),
                lambda message: None)
            diagnostic_summary = _preflight_diagnostics(directory)
            diagnostic_report, diagnostic_files = _publish_preflight_report(self, workspace, validation_id, directory, 'passed', diagnostic_summary)
            artifacts = [diagnostic_report, *diagnostic_files]
            result.update(validation_id=validation_id, installation=installation['label'], elapsed_seconds=round(time.monotonic()-started, 3),
                          artifacts=artifacts,
                          vendor_artifacts=[name for name in ('model.inp', 'model.dat', 'model.msg', 'model.sta', 'datacheck.log', 'solver.log') if (directory/name).is_file()],
                          diagnostic_report=diagnostic_report, diagnostic_summary=diagnostic_summary)
            with self.lock:
                record['last_preflight'] = dict(status='passed', checked_at=stamp(), result=result,
                                                artifacts=result.get('artifacts', []), diagnostic_report=diagnostic_report,
                                                diagnostic_summary=diagnostic_summary)
                self.save()
            return result
        except Exception as exc:
            diagnostics = str(exc)
            diagnostic_summary = _preflight_diagnostics(directory)
            lines = diagnostic_summary.get('messages') or []
            if lines:
                diagnostics = (diagnostics + '\n' + '\n'.join(lines[-80:])).strip()
            diagnostic_report, diagnostic_files = _publish_preflight_report(self, workspace, validation_id, directory, 'failed', diagnostic_summary)
            artifacts = [diagnostic_report, *diagnostic_files]
            vendor_artifacts = [name for name in ('model.inp', 'model.dat', 'model.msg', 'model.sta', 'datacheck.log', 'solver.log') if (directory/name).is_file()]
            with self.lock:
                record['last_preflight'] = dict(status='failed', checked_at=stamp(), message=str(exc), diagnostics=diagnostics,
                                                artifacts=artifacts, vendor_artifacts=vendor_artifacts, diagnostic_report=diagnostic_report,
                                                diagnostic_summary=diagnostic_summary)
                self.save()
            return dict(status='failed', message='Abaqus 输入数据检查未通过', diagnostics=diagnostics,
                        validation_id=validation_id, installation=installation['label'],
                        elapsed_seconds=round(time.monotonic()-started, 3),
                        artifacts=artifacts, vendor_artifacts=vendor_artifacts, diagnostic_report=diagnostic_report, diagnostic_summary=diagnostic_summary)
        finally:
            self.cancels.pop(check_id, None)
            if acquired: self.slots.release()
    def inspect_validation(self, workspace, validation_id):
        """Inspect the ordered Abaqus document without exposing its raw text."""
        record = self.owned('validations', validation_id, workspace)
        source = read(Path(self.owned('files', record['file_id'], workspace)['path']))
        if not isinstance(source, dict) or source.get('schema_version') != 'abaqus-deck/v1':
            raise ValueError('当前校验结果不是开放式 Abaqus 输入档案')
        text = render_deck(source)
        summary = document_summary(parse_document(text))
        referenced=[item.get('path') or item.get('source') for item in source.get('asset_refs', []) if isinstance(item, dict)]
        referenced += [item for item in source.get('asset_refs', []) if isinstance(item, str)]
        summary.update(validation_id=validation_id, title=source.get('title') or 'Abaqus 前处理模型',
                       assets=[item.get('path') for item in source.get('assets', []) if isinstance(item, dict)] + referenced)
        prepared = record.get('prepared') or {}
        if prepared.get('include_dependencies') is not None:
            summary['include_dependencies'] = prepared['include_dependencies']
        mesh_keys = ('node_count', 'element_count', 'preview_element_count', 'element_types', 'preview_supported', 'preview_warning')
        mesh_summary = {key: prepared[key] for key in mesh_keys if key in prepared}
        if mesh_summary:
            summary['mesh_summary'] = mesh_summary
        return summary
    def edit_validation(self, workspace, validation_id, operations, title=None):
        """Create a new immutable validation revision from an Abaqus document."""
        record = self.owned('validations', validation_id, workspace)
        source_file = self.owned('files', record['file_id'], workspace)
        source = read(Path(source_file['path']))
        if not isinstance(source, dict) or source.get('schema_version') != 'abaqus-deck/v1':
            raise ValueError('当前校验结果不是开放式 Abaqus 输入档案，不能用关键字编辑器修改')
        current = render_deck(source)
        before_document = parse_document(current)
        edited = edit_document(before_document, operations)
        diff = document_diff(before_document, edited)
        updated = dict(source, deck=edited.render(), revision_of=validation_id)
        if title is not None:
            updated['title'] = str(title).strip() or source.get('title') or 'Abaqus 前处理模型'
        uploaded = self.upload(workspace, updated)
        validation = self.validate(workspace, uploaded['file_id'], record['installation_id'])
        return dict(ok=True, revision_of=validation_id, validation_id=validation['validation_id'],
                    title=updated.get('title') or 'Abaqus 前处理模型',
                    summary=document_summary(parse_document(updated['deck'])),
                    diff=diff,
                    prepared=validation.get('prepared', {}), node_count=validation.get('node_count', 0),
                    element_count=validation.get('element_count', 0))
    def validation_input(self, workspace, validation_id):
        record = self.owned('validations', validation_id, workspace)
        file = Path(record['path'])/'model.inp'
        if not file.is_file(): raise ValueError('当前校验结果没有输入文件')
        return file
    def submit(self, workspace, validation, key):
        record=self.owned('validations',validation,workspace)
        if record.get('geometry_only'):
            raise ValueError('当前输入只是几何预览，不能直接提交。请补全完整 Abaqus 输入文件中的材料、截面、边界、载荷、分析步和输出请求后重新校验。')
        if not isinstance(key,str) or not 1<=len(key)<=160: raise ValueError('必须提供有效的幂等提交标识')
        token=workspace+':'+key
        with self.lock:
            previous=self.data['idempotency'].get(token)
            if previous:
                job=self.data['jobs'][previous]
                if job['validation_id']!=validation: raise ValueError('幂等标识已经用于另一份输入')
                return job
            if sum(j['status'] in ('queued','running','cancel_requested') for j in self.data['jobs'].values())>=100: raise ValueError('本地任务队列已满')
            identity='run-'+uuid4().hex
            directory=self.asset(workspace,'results/'+identity); directory.mkdir(parents=True)
            for name,digest in record['input_hashes'].items():
                source=Path(record['path'])/name
                content=source.read_bytes()
                if hashlib.sha256(content).hexdigest()!=digest: raise ValueError('校验后的输入已修改，不能提交')
                target = directory / Path(name)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
            source=self.owned('files',record['file_id'],workspace)
            content=Path(source['path']).read_bytes()
            if hashlib.sha256(content).hexdigest()!=source['sha256']: raise ValueError('源输入已修改，请重新校验')
            (directory/'input.json').write_bytes(content)
            job=dict(job_id=identity,workspace_id=workspace,validation_id=validation,installation_id=record['installation_id'],
                     installation=record['installation'],title=json.loads(content).get('title', '有限元计算'),timeout_seconds=3600,status='queued',message='等待本地计算资源',progress=None,created_at=stamp(),directory=str(directory))
            self.data['jobs'][identity]=job; self.data['idempotency'][token]=identity; self.save()
            cancel=threading.Event(); self.cancels[identity]=cancel
        self.update_state(workspace,job_id=identity)
        self._launch(identity, cancel)
        return dict(job)
    def _launch(self, identity, cancel=None):
        cancel = cancel or threading.Event(); self.cancels[identity] = cancel
        thread=threading.Thread(target=self.execute,args=(identity,cancel),daemon=True); self.threads.append(thread); thread.start()
    def execute(self, identity, cancel):
        job=self.data['jobs'][identity]; start=time.monotonic(); acquired=False
        def update(**values):
            with self.lock: job.update(values,updated_at=stamp()); self.save()
        try:
            while not acquired:
                if cancel.is_set(): raise Cancelled('已取消')
                with self.lock:
                    pending=sorted((j for j in self.data['jobs'].values() if j['status']=='queued'),key=lambda j:j['created_at'])
                    first=bool(pending and pending[0]['job_id']==identity)
                    if first: acquired=self.slots.acquire(blocking=False)
                    if acquired: update(status='running',started_at=stamp())
                if not acquired: cancel.wait(.2)
            start=time.monotonic()
            if cancel.is_set(): raise Cancelled('已取消')
            update(status='running',started_at=stamp())
            install=Installation(**{k:job['installation'][k] for k in Installation.__dataclass_fields__})
            manifest=self.adapters[install.adapter].execute(install,Path(job['directory']),
                lambda argv,directory,log,timeout:run_vendor(argv,directory,log,max(.01,3600-(time.monotonic()-start)),cancel,
                    initialization=(job['installation'].get('launch') or {}).get('initialization')),lambda message:update(message=message))
            if cancel.is_set(): raise Cancelled('已取消')
            if (not manifest.get('fields') or not manifest.get('frames')) and not manifest.get('raw_results_only'):
                raise ValueError('求解结束但未得到可读取的场数据')
            update(status='completed',message='计算完成',progress=1,finished_at=stamp())
        except Cancelled: update(status='cancelled',message='任务已取消',finished_at=stamp())
        except Exception as exc: update(status='failed',message=str(exc),finished_at=stamp())
        finally:
            if acquired: self.slots.release()
            update(elapsed_seconds=round(time.monotonic()-start,3))
            with self.lock:
                with (self.root/'usage.jsonl').open('a',encoding='utf8') as stream:
                    stream.write(json.dumps({k:job.get(k) for k in ('job_id','workspace_id','installation_id','status','elapsed_seconds','started_at','finished_at')})+'\n')
            self.cancels.pop(identity,None)
    def cancel(self, workspace, identity):
        with self.lock:
            job=self.owned('jobs',identity,workspace)
            if job['status'] not in ('queued','running','cancel_requested','finalizing'): return job
            if event:=self.cancels.get(identity):
                job.update(status='cancel_requested',message='正在取消'); self.save()
                event.set()
            return job
    def public_job(self, job):
        installation=job.get('installation') or {}
        ws_record = self.data.get('workspaces', {}).get(job.get('workspace_id'), {})
        ws_path = str(ws_record.get('path') or '')
        return {k:v for k,v in dict(job,installation=None,solver_name=installation.get('label', '有限元求解器'),
            solver_version=installation.get('version',''),workspace_path=ws_path,
            title=job.get('title') or '有限元计算').items() if k not in ('installation','directory')}
    def list_jobs(self, query):
        def value(key, default=''): return query.get(key,[default])[0]
        lower,upper=date_interval(value('since'),value('until'))
        sort=value('sort','created_at')
        if sort not in ('created_at','finished_at'): raise ValueError('排序字段无效')
        active=('queued','running','cancel_requested','finalizing')
        with self.lock:
            all_jobs=list(self.data['jobs'].values()); records=[]
            for job in all_jobs:
                if value('workspace_id') and job['workspace_id']!=value('workspace_id'): continue
                item=self.public_job(job)
                if value('workspace_prefix') and (not item['workspace_path'] or not _safe_is_relative_to(item['workspace_path'], value('workspace_prefix'))): continue
                status=value('status')
                if status and not (job['status'] in active if status=='active' else job['status'] not in active if status=='terminal' else job['status']==status): continue
                if value('archived')!='all' and bool(job.get('archived'))!=(value('archived')=='true'): continue
                if value('q').casefold() not in item['title'].casefold(): continue
                if not lower<=timestamp(job['created_at'])<=upper: continue
                records.append(item)
            records.sort(key=lambda j:(timestamp(j.get(sort)),j['job_id']),reverse=True)
            offset=max(0,int(value('offset','0'))); limit=max(1,min(100,int(value('limit','30'))))
            return dict(jobs=records[offset:offset+limit],total=len(records),active_count=sum(j['status'] in active for j in all_jobs))
    def detail(self, workspace, identity):
        job=self.owned('jobs',identity,workspace)
        validation=self.data['validations'].get(job.get('validation_id'), {})
        source=self.data['files'].get(validation.get('file_id'), {})
        raw_source_path = source.get('path')
        source_path = raw_source_path if (raw_source_path and Path(raw_source_path).is_file()) else None
        # Prepared model.json is copied into the job directory at submission.
        snapshot=Path(job['directory'])/'input.json'
        input_path = str(snapshot) if snapshot.is_file() else None
        return dict(self.public_job(job),source_path=source_path or raw_source_path,input_path=input_path,result_path=job['directory'],
                    effective_parameters=read(snapshot),results_available=job['status']=='completed' and Path(job['directory']).is_dir())
    def metadata(self, workspace, identity, changes):
        with self.lock:
            job=self.owned('jobs',identity,workspace)
            if 'title' in changes:
                title=str(changes['title']).strip()
                if not 1<=len(title)<=160: raise ValueError('任务名称需要 1 至 160 个字符')
                job['title']=title
            if 'archived' in changes:
                if job['status'] in ('queued','running','cancel_requested','finalizing'): raise ValueError('进行中的任务不能归档')
                if not isinstance(changes['archived'],bool): raise ValueError('archived 必须为布尔值')
                job['archived']=changes['archived']
            job['updated_at']=stamp(); self.save(); return self.public_job(job)
    def retry(self, workspace, identity, payload):
        with self.lock:
            old=self.owned('jobs',identity,workspace)
            if old['status'] in ('queued','running','cancel_requested','finalizing'): raise ValueError('请等待任务结束')
            key=payload.get('idempotency_key') if isinstance(payload, dict) else None
            if key is None:
                key=uuid4().hex
            if not isinstance(key,str) or not key: raise ValueError('重试需要幂等标识')
            derived_key='retry-'+hashlib.sha256((identity+':'+key).encode('utf-8')).hexdigest()[:48]
            for candidate_key in (derived_key, key):
                previous=self.data['idempotency'].get(workspace+':'+candidate_key)
                if previous and previous in self.data['jobs']:
                    job=self.owned('jobs',previous,workspace)
                    if job.get('parent_job_id')==identity:
                        return self.public_job(job)
                    if candidate_key == key and job.get('job_id') != identity:
                        raise ValueError('幂等标识已经用于其他任务')
            old_dir = Path(old['directory'])
            old_val = self.data['validations'].get(old.get('validation_id'), {})
            old_val_dir = Path(old_val['path']) if old_val.get('path') else None
            source=read(old_dir/'input.json')
            if source is None and old_val.get('file_id') in self.data['files']:
                source=read(Path(self.data['files'][old_val['file_id']]['path']))
            if source is None:
                raise ValueError('原作业的外部源文件与内部运行输入快照均已被清理，无法重建输入；请在原对话重新校验并提交')
            snap_dirs = [d for d in (old_dir, old_val_dir) if d is not None and d.is_dir()]
            file=self.upload(workspace,source)
            validation=self.validate(workspace,file['file_id'],old['installation_id'],_snapshot_dirs=tuple(snap_dirs))
            job=self.submit(workspace,validation['validation_id'],derived_key)
            self.data['jobs'][job['job_id']].update(parent_job_id=identity,title=old.get('title'))
            self.save(); return self.public_job(self.data['jobs'][job['job_id']])
    def results(self, workspace, identity):
        job=self.owned('jobs',identity,workspace)
        if job['status']!='completed': raise ValueError('任务尚未成功完成')
        directory=Path(job['directory']); manifest=read(directory/'preview/manifest.json')
        # Keep the vendor's native reports available even when the lightweight
        # viewer has no representation for a field or element family.
        native_suffixes = {'.odb','.rst','.inp','.dat','.msg','.out','.log','.sta','.com','.prt','.sim','.fil','.res','.mdl','.stt','.json','.csv'}
        return dict(manifest,job_id=identity,artifacts=[dict(filename=p.name,size=p.stat().st_size) for p in directory.iterdir() if p.is_file() and p.suffix.lower() in native_suffixes])
    def frame(self, workspace, identity, index):
        manifest=self.results(workspace,identity)
        if not 0<=index<len(manifest['frames']): raise ValueError('时间帧不存在')
        return read(Path(self.owned('jobs',identity,workspace)['directory'])/'preview'/manifest['frames'][index]['frame_id'])
    def discover(self, paths):
        if not isinstance(paths,list) or len(paths)>8 or any(not isinstance(p,str) for p in paths): raise ValueError('检测路径无效')
        with self.lock:
            if self.discovery and self.discovery['status']=='running': return dict(self.discovery)
            self.discovery=dict(id=uuid4().hex,status='running',message='正在查找本机求解器',checked=0,found=0)
            cancel=threading.Event(); self.cancels['discovery']=cancel
        thread=threading.Thread(target=self._discover,args=(paths,cancel),daemon=True); self.threads.append(thread); thread.start()
        return dict(self.discovery)
    def _discover(self, paths, cancel):
        try:
            candidates=[]
            for adapter in self.adapters.values():
                if cancel.is_set(): raise Cancelled()
                candidates.extend(adapter.discover(paths))
            self.discovery['found']=len(candidates)
            for installation in candidates:
                if cancel.is_set(): raise Cancelled()
                self.discovery['message']='正在验证 '+installation.label+' 的求解和结果读取'
                directory=self.root/'probes'/uuid4().hex; directory.mkdir(parents=True)
                adapter=self.adapters[installation.adapter]
                item=dict(asdict(installation),capabilities=adapter.capabilities,status='checking',checked_at=stamp())
                with self.lock:
                    previous = self.data['installations'].get(installation.id, {})
                    if previous.get('launch') is not None:
                        item['launch'] = copy.deepcopy(previous['launch'])
                    self.data['installations'][installation.id]=item; self.save()
                try:
                    adapter.prepare(PROBE_MODEL,directory)
                    manifest=adapter.execute(installation,directory,lambda *a:run_vendor(*a,cancel,
                        initialization=(item.get('launch') or {}).get('initialization')),lambda m:None)
                    if not manifest.get('fields') or not manifest.get('frames'): raise ValueError('无法读取验证结果')
                    item.update(status='ready',message='本机单核线弹性静力求解及结果读取已通过',verified_modules=adapter.capabilities['modules'])
                except Cancelled: item.update(status='unverified',message='验证已取消'); raise
                except Exception as exc: item.update(status='unavailable',message=str(exc))
                finally:
                    item['checked_at']=stamp(); item['diagnostic_directory']=str(directory)
                    with self.lock: self.save()
                self.discovery['checked']+=1
            self.discovery.update(status='completed',message='检测完成')
        except Cancelled: self.discovery.update(status='cancelled',message='检测已取消')
        except Exception as exc: self.discovery.update(status='failed',message=str(exc))
        finally: self.cancels.pop('discovery',None)
    def close(self):
        for event in list(self.cancels.values()): event.set()
        for thread in self.threads: thread.join(timeout=3)
