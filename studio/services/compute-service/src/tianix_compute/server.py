"""Local authenticated HTTP gateway, also usable standalone outside PartiCraft Studio."""
import argparse
import hmac
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import time
from pathlib import Path
from urllib.parse import urlsplit, parse_qs, unquote, quote
from urllib.request import ProxyHandler, Request, build_opener, urlopen
from urllib.error import HTTPError, URLError
from .store import ComputeStore
from .protocol_gateway import ProtocolGateway
from tianix_solver_sdk.integration import (
    SolverIntegrationError, definitely_unsent, unknown_outcome,
    ensure_loopback_no_proxy,
    normalize_loopback_url,
)
import tianix_solver_sdk.solver_discovery as _solver_discovery
from tianix_solver_sdk.solver_discovery import (
    build_cuda_runtime_missing_payload,
    build_cuda_unavailable_hardware_payload,
    build_solver_not_installed_payload,
    discover_unified_solver_entry,
    looks_like_cuda_runtime_missing_text,
)

_ORIG_SRV_DISCOVER_ENTRY = discover_unified_solver_entry
from tianix_solver_sdk.distribution import preprocessing_only, unavailable, ReferenceClient

_LOOPBACK_HOSTS = frozenset({'127.0.0.1', 'localhost', '::1'})
_NO_PROXY_OPENER = build_opener(ProxyHandler({}))
_LOOPBACK_RETRY_DELAYS = (0.15, 0.35, 0.75)

MAX_BODY=24*1024*1024

class ComputeHTTPServer(ThreadingHTTPServer):
    # Buffer ordinary UI/tool request bursts while the accept loop is briefly
    # descheduled. This is a transport backlog, not numerical job concurrency.
    request_queue_size = 128

class _BoundedInput:
    def __init__(self, stream, length):
        self.stream, self.remaining = stream, length
    def read(self, size=-1):
        if not self.remaining:
            return b''
        block = self.stream.read(self.remaining if size < 0 else min(size, self.remaining))
        self.remaining -= len(block)
        if not block and self.remaining:
            raise ValueError('资产传输在 Content-Length 之前结束。')
        return block

def handler(store,key,upstream,upstream_key):
    upstream = normalize_loopback_url(upstream)
    gateway = ProtocolGateway(store.root, upstream, upstream_key)
    pending_validations = {}
    def _discover_local_entry():
        runtime_raw = os.environ.get('PARTICRAFT_RUNTIME_ROOT')
        rt_path = Path(runtime_raw) if runtime_raw else None
        if discover_unified_solver_entry is not _ORIG_SRV_DISCOVER_ENTRY:
            return discover_unified_solver_entry(env=os.environ, runtime_root=rt_path)
        return gateway.discover_local_solver_entry(env=os.environ, runtime_root=rt_path)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args): pass
        def reply(self,value,status=200,content_type='application/json; charset=utf-8'):
            data=value if isinstance(value,bytes) else json.dumps(value,ensure_ascii=False,allow_nan=False).encode()
            self.send_response(status); self.send_header('Content-Type',content_type); self.send_header('Content-Length',str(len(data)))
            self.send_header('Access-Control-Allow-Origin','*'); self.send_header('Cache-Control','no-store'); self.end_headers(); self.wfile.write(data)
        def do_OPTIONS(self):
            self.send_response(204); self.send_header('Access-Control-Allow-Origin','*')
            self.send_header('Access-Control-Allow-Headers','Authorization,Content-Type,X-Workspace-Id,X-Validation-Request-Id,X-File-Name,X-Artifact-Name,X-Artifact-Media-Type,X-Artifact-Role,X-Job-Title'); self.send_header('Access-Control-Allow-Methods','GET,POST,OPTIONS'); self.end_headers()
        def do_GET(self): self.dispatch()
        def do_POST(self): self.dispatch()
        def preprocessing_unavailable(self, size):
            if self.command == 'POST':
                if not 0 <= size <= MAX_BODY:
                    return self.reply(dict(error=dict(message='输入超过24 MiB限制')), 413)
                # An early close with an unread POST body can reset Windows'
                # TCP connection before the client receives the 503. Consume
                # exactly the validated length, without parsing or retaining it.
                source = _BoundedInput(self.rfile, size)
                while source.read(64 * 1024):
                    pass
            return self.reply(unavailable(), 503)
        def stream(self, source, size=None, content_type='application/octet-stream', status=200):
            self.send_response(status)
            self.send_header('Content-Type',content_type)
            if size is not None: self.send_header('Content-Length',str(size))
            self.send_header('Access-Control-Allow-Origin','*'); self.send_header('Cache-Control','no-store')
            self.send_header('Connection','close'); self.end_headers(); self.close_connection=True
            while chunk:=source.read(1024*1024): self.wfile.write(chunk)
        def public_proxy(self, size):
            route=urlsplit(self.path).path
            binary_upload = self.command=='POST' and route=='/solver/v1/artifacts'
            raw=None if binary_upload else self.rfile.read(size) if size else None
            data=_BoundedInput(self.rfile,size) if binary_upload else raw
            allowed=('content-type','x-validation-request-id','x-workspace-id','x-artifact-name','x-artifact-media-type','x-artifact-role')
            base_headers={name:value for name,value in self.headers.items() if name.lower() in allowed}
            if self.command=='POST': base_headers['Content-Length']=str(size)
            initial_upstream=normalize_loopback_url(gateway.upstream or upstream)
            upstream_host=(urlsplit(initial_upstream).hostname or '').lower()
            is_loopback=upstream_host in _LOOPBACK_HOSTS
            is_local_managed=is_loopback and gateway._is_local_loopback_upstream()
            retry_delays=list(_LOOPBACK_RETRY_DELAYS) if (is_local_managed and self.command == 'GET') else []
            workspace = self.headers.get('X-Workspace-Id', '')
            validating = self.command == 'POST' and route == '/solver/v1/validations'
            lookup = self.command == 'GET' and route.startswith('/solver/v1/validation-requests/')
            request_id = route.split('/')[-1] if lookup else self.headers.get('X-Validation-Request-Id')
            request_body = json.loads(raw) if raw else {}
            if validating and request_id and workspace == request_body.get('workspace_id'):
                now = time.monotonic()
                with gateway.lock:
                    for key, (expires, _) in list(pending_validations.items()):
                        if expires <= now:
                            del pending_validations[key]
                    pending_validations.setdefault((initial_upstream, workspace, request_id), (now + 1500, request_body))
            last_url_error=None
            for attempt in range(len(retry_delays) + 1):
                active_upstream=normalize_loopback_url(gateway.upstream or upstream)
                active_host=(urlsplit(active_upstream).hostname or '').lower()
                active_is_loopback=active_host in _LOOPBACK_HOSTS
                active_is_local=active_is_loopback and gateway._is_local_loopback_upstream()
                opener=_NO_PROXY_OPENER.open if active_is_loopback else urlopen
                active_token=gateway.token if gateway.token is not None else upstream_key
                headers=dict(base_headers)
                headers['Authorization']='Bearer '+active_token
                req=Request(active_upstream.rstrip('/')+self.path,data=data,method=self.command,headers=headers)
                try:
                    with opener(req,timeout=630 if validating else 180) as response:
                        content_type=response.headers.get('Content-Type','application/json')
                        if 'json' in content_type and not route.endswith('/content'):
                            payload=response.read()
                            result = json.loads(payload)
                            if validating or (lookup and response.status == 200):
                                with gateway.lock:
                                    entry = pending_validations.pop((active_upstream, workspace, request_id), None)
                                if validating or (entry and entry[0] > time.monotonic()):
                                    gateway.observe('POST', '/solver/v1/validations',
                                                    request_body if validating else entry[1], result, workspace=workspace)
                            else:
                                gateway.observe(self.command,self.path,request_body,result,
                                                workspace=workspace,title=self.headers.get('X-Job-Title',''))
                            try:
                                return self.reply(payload,response.status,content_type)
                            except ConnectionError:
                                return
                        try:
                            return self.stream(response,response.headers.get('Content-Length'),content_type,response.status)
                        except (OSError, HTTPException):
                            self.close_connection = True
                            return
                except HTTPError as error:
                    try:
                        err_body = error.read()
                    except (OSError, HTTPException) as interrupted:
                        if self.command != 'GET':
                            raise unknown_outcome(self.command, route, request_id) from interrupted
                        raise
                    err_ctype = error.headers.get('Content-Type','application/json')
                    if active_is_local and err_body:
                        err_text = err_body.decode('utf-8', errors='replace')
                        if looks_like_cuda_runtime_missing_text(err_text):
                            cuda_diag = gateway.diagnose_local_cuda()
                            if cuda_diag.get('error_code') == 'cuda_runtime_missing':
                                return self.reply(build_cuda_runtime_missing_payload(cuda_diag, upstream_reason=err_text[:400]), 503)
                            if cuda_diag.get('status') in ('unsupported', 'driver-outdated', 'driver-unavailable'):
                                return self.reply(build_cuda_unavailable_hardware_payload(cuda_diag, upstream_reason=err_text[:400]), 503)
                    return self.reply(err_body,error.code,err_ctype)
                except (OSError, HTTPException, ValueError) as error:
                    if self.command != 'GET' and not definitely_unsent(error):
                        raise unknown_outcome(self.command, route, request_id) from error
                    last_url_error=error if isinstance(error, URLError) else URLError(error)
                    if retry_delays and active_is_local and attempt == 0:
                        if not gateway._recover_upstream() and _discover_local_entry() is None:
                            break
                    if attempt < len(retry_delays):
                        time.sleep(retry_delays[attempt])
                        continue
            if is_local_managed and gateway._is_local_loopback_upstream():
                if _discover_local_entry() is None:
                    return self.reply(
                        build_solver_not_installed_payload(env=os.environ, code='SOLVER_NOT_INSTALLED'),
                        503,
                    )
                cuda_diag = gateway.diagnose_local_cuda()
                if cuda_diag.get('error_code') == 'cuda_runtime_missing':
                    return self.reply(
                        build_cuda_runtime_missing_payload(
                            cuda_diag,
                            upstream_reason=str(last_url_error.reason if last_url_error else 'unavailable'),
                        ),
                        503,
                    )
                if cuda_diag.get('status') in ('unsupported', 'driver-outdated', 'driver-unavailable'):
                    reason_str = str(last_url_error.reason if last_url_error else 'unavailable')
                    return self.reply(
                        dict(
                            code='SOLVER_SERVICE_UNAVAILABLE',
                            message='无法连接本地公共求解服务（当前设备未具备支持 CUDA 12 的 NVIDIA 显卡或驱动，请检查硬件/驱动或改用远程求解服务）。',
                            retryable=False,
                            cuda_status=cuda_diag.get('cuda_status'),
                            error_code=cuda_diag.get('error_code'),
                            nvidia_gpu_detected=False,
                            requires_user_confirmation=False,
                            details={
                                'reason': reason_str,
                                'cuda_status': cuda_diag.get('cuda_status'),
                                'error_code': cuda_diag.get('error_code'),
                                'nvidia_gpu_detected': False,
                                'requires_user_confirmation': False,
                            },
                        ),
                        502,
                    )
            return self.reply(dict(code='SOLVER_SERVICE_UNAVAILABLE',
                                   message='无法连接本地公共求解服务（若求解引擎正在启动或刚完成 CUDA 配置，请稍候数秒后重试）。',
                                   retryable=True,details={'reason':str(last_url_error.reason if last_url_error else 'unavailable')}),502)
        def legacy(self, raw):
            route=urlsplit(self.path).path
            query=parse_qs(urlsplit(self.path).query)
            body=json.loads(raw) if raw else {}
            workspace=self.headers.get('X-Workspace-Id','')
            if self.command=='GET' and route=='/v1/health':
                return self.reply(dict(ok=True,backend_type='public-protocol-gateway',protocol='/solver/v1'))
            if self.command=='POST' and route=='/v1/runtime/refresh':
                return self.reply(gateway.refresh_runtime_environment(restart_upstream=bool(body.get('restart_upstream', False))))
            if self.command=='GET' and route=='/v1/jobs':
                return self.reply(gateway.jobs(query))
            parts=route.split('/')
            if len(parts)>=4 and parts[1:3]==['v1','jobs']:
                identity=unquote(parts[3])
                if len(parts)==4 or len(parts)==5 and parts[4]=='detail':
                    if self.command=='GET': return self.reply(gateway.detail(identity,workspace))
                if len(parts)==5 and parts[4]=='results' and self.command=='GET':
                    return self.reply(gateway.results(identity,query.get('phase',['all'])[0],workspace))
                if len(parts)==5 and parts[4]=='grid' and self.command=='GET':
                    fmt=query.get('format',['binary'])[0]
                    is_binary=fmt!='json'
                    frame_idx=int(query.get('frame',['0'])[0])
                    result=gateway.grid(identity,frame_idx,workspace,binary=is_binary,revision=query.get('revision',[None])[0])
                    return self.reply(result,content_type='application/octet-stream' if is_binary else 'application/json; charset=utf-8')
                if len(parts)==6 and parts[4]=='frames' and self.command=='GET':
                    binary=query.get('format',[''])[0]=='binary'
                    include_grid=query.get('include_grid',[''])[0].lower() in ('1','true','yes')
                    req_phase=query.get('phase',['all'])[0]
                    raw_field=query.get('field',[None])[0]
                    eff_field=raw_field.strip() if isinstance(raw_field,str) and raw_field.strip() else None
                    raw_pf=query.get('phase_fields',[None])[0]
                    parsed_pf=None
                    if isinstance(raw_pf,str) and raw_pf.strip():
                        pf_str=raw_pf.strip()
                        if pf_str.startswith('{'):
                            try:
                                pf_obj=json.loads(pf_str)
                            except ValueError as exc:
                                raise ValueError('phase_fields 查询参数格式无效。') from exc
                            if not isinstance(pf_obj,dict) or not all(isinstance(k,str) and isinstance(v,str) for k,v in pf_obj.items()):
                                raise ValueError('phase_fields 必须是相名到字段名的字符串映射。')
                            cleaned_pf={k.strip():v.strip() for k,v in pf_obj.items() if k.strip() and v.strip()}
                            if cleaned_pf:
                                parsed_pf=cleaned_pf
                                if eff_field is None and req_phase and req_phase!='all':
                                    aliases=[req_phase]
                                    if req_phase=='water': aliases.append('fluid')
                                    elif req_phase=='fluid': aliases.append('water')
                                    elif req_phase=='rigid_surface': aliases.append('rigid')
                                    elif req_phase=='rigid': aliases.append('rigid_surface')
                                    for cand in aliases:
                                        if cand in cleaned_pf:
                                            eff_field=cleaned_pf[cand]
                                            break
                                    if eff_field is None and len(cleaned_pf)==1:
                                        eff_field=next(iter(cleaned_pf.values()))
                        elif eff_field is None:
                            eff_field=pf_str
                    result=gateway.frame(identity,int(parts[5]),req_phase,workspace,
                                         binary=binary,limit=int(query.get('max_points',['0'])[0]),revision=query.get('revision',[None])[0],
                                         field=eff_field,phase_fields=parsed_pf,include_grid=include_grid)
                    return self.reply(result,content_type='application/octet-stream' if binary else 'application/json; charset=utf-8')
                if len(parts)==5 and parts[4]=='materialize-results' and self.command=='POST':
                    return self.reply(gateway.materialize_results(identity,workspace))
                if len(parts)==5 and parts[4]=='pause' and self.command=='POST':
                    return self.reply(gateway.pause(identity,workspace))
                if len(parts)==5 and parts[4]=='resume' and self.command=='POST':
                    return self.reply(gateway.resume(identity,workspace))
                if len(parts)==5 and parts[4]=='cancel' and self.command=='POST':
                    return self.reply(gateway.cancel(identity,workspace))
                if len(parts)==5 and parts[4]=='retry' and self.command=='POST':
                    return self.reply(gateway.retry(identity,body,workspace),202)
                if len(parts)==5 and parts[4]=='metadata' and self.command=='POST':
                    return self.reply(gateway.metadata(identity,body,workspace))
            if len(parts)==5 and parts[1:3]==['v1','files'] and parts[4]=='content' and self.command=='GET':
                artifact_id=unquote(parts[3])
                try: target=gateway.legacy.file(artifact_id)
                except KeyError:
                    client,artifact=gateway.artifact(artifact_id,workspace)
                    with client._open('GET','/solver/v1/artifacts/'+quote(artifact_id,safe='')+'/content') as source:
                        return self.stream(source,source.headers.get('Content-Length'),source.headers.get('Content-Type','application/octet-stream'))
                with target.open('rb') as source: return self.stream(source,target.stat().st_size)
            return self.reply(dict(code='LEGACY_EXECUTION_RETIRED',retryable=False,
                message='旧版建模与求解接口已退役。新计算请发现 /solver/v1 的精确能力、配置档案并重新校验；历史结果仍可读取。'),410)
        def dispatch(self):
            if not hmac.compare_digest(self.headers.get('Authorization',''),'Bearer '+key):
                if self.path.startswith('/solver/v1/'):
                    return self.reply(dict(code='UNAUTHENTICATED',message='未通过本地服务身份验证。',retryable=False),401)
                return self.reply(dict(error=dict(message='未通过本地服务身份验证')),401)
            try:
                size=int(self.headers.get('Content-Length',0))
                if preprocessing_only():
                    route = urlsplit(self.path).path
                    if self.command == 'POST' and (route in ('/solver/v1/jobs', '/compute/v1/jobs')
                            or route.endswith(('/retry', '/resume', '/preflight'))):
                        return self.preprocessing_unavailable(size)
                    if route.startswith('/solver/v1/'):
                        reference = ReferenceClient()
                        if self.command == 'GET' and route == '/solver/v1/protocol':
                            return self.reply(reference.protocol())
                        if self.command == 'GET' and route == '/solver/v1/solvers':
                            return self.reply(reference.solvers())
                        if self.command == 'GET' and route == '/solver/v1/profile':
                            qs = parse_qs(urlsplit(self.path).query)
                            return self.reply(reference.profile(
                                section=(qs.get('section') or [None])[0],
                                sections=(qs.get('sections') or [None])[0],
                                view=(qs.get('view') or [None])[0],
                            ))
                        return self.preprocessing_unavailable(size)
                if self.path.startswith('/solver/v1/'):
                    if size<0: raise ValueError('Content-Length 必须非负。')
                    return self.public_proxy(size)
                if not 0<=size<=MAX_BODY: return self.reply(dict(error=dict(message='输入超过24 MiB限制')),413)
                raw=self.rfile.read(size) if size else None
                if self.path.startswith('/v1/'):
                    return self.legacy(raw)
                route=urlsplit(self.path).path; body=json.loads(raw) if raw else {}; workspace=self.headers.get('X-Workspace-Id','')
                if route=='/compute/v1/health': return self.reply(dict(ok=True,service='tianix-compute'))
                if route=='/compute/v1/runtime/refresh' and self.command=='POST':
                    return self.reply(gateway.refresh_runtime_environment(restart_upstream=bool(body.get('restart_upstream', False))))
                if route=='/compute/v1/installations' and self.command=='GET':
                    try: public=gateway.installations()
                    except SolverIntegrationError: public=[]
                    return self.reply(dict(installations=[*public,*store.installations()]))
                installation_parts = route.split('/')
                if len(installation_parts)==6 and installation_parts[1:4]==['compute','v1','installations'] and installation_parts[5]=='launch' and self.command=='POST':
                    return self.reply(store.configure_launch(unquote(installation_parts[4]), body))
                if route=='/compute/v1/discovery':
                    return self.reply(store.discover(body.get('paths',[])) if self.command=='POST' else store.discovery or dict(status='idle'))
                if route=='/compute/v1/discovery/cancel' and self.command=='POST':
                    if event:=store.cancels.get('discovery'): event.set()
                    return self.reply(dict(ok=True))
                if route=='/compute/v1/workspaces' and self.command=='POST': return self.reply(store.register(body['path']))
                if route=='/compute/v1/jobs' and self.command=='GET': return self.reply(store.list_jobs(parse_qs(urlsplit(self.path).query)))
                store.workspace(workspace)
                if route=='/compute/v1/state' and self.command=='GET':
                    return self.reply(store.state(workspace,parse_qs(urlsplit(self.path).query).get('known_revision',[None])[0]))
                if route=='/compute/v1/files' and self.command=='POST': return self.reply(store.upload(workspace,body),201)
                if route=='/compute/v1/validations' and self.command=='POST': return self.reply(store.validate(workspace,body['file_id'],body['installation_id']),201)
                validation_parts=route.split('/')
                if len(validation_parts)==6 and validation_parts[1:4]==['compute','v1','validations']:
                    validation_id=validation_parts[4]; operation=validation_parts[5]
                    if operation=='preflight' and self.command=='POST': return self.reply(store.preflight(workspace,validation_id))
                    if operation=='inspect' and self.command=='GET': return self.reply(store.inspect_validation(workspace,validation_id))
                    if operation=='edit' and self.command=='POST': return self.reply(store.edit_validation(workspace,validation_id,body.get('operations'),body.get('title')))
                    if operation=='input' and self.command=='GET':
                        file=store.validation_input(workspace,validation_id); data=file.read_bytes()
                        self.send_response(200); self.send_header('Content-Type','text/plain; charset=utf-8'); self.send_header('Content-Length',str(len(data))); self.send_header('Access-Control-Allow-Origin','*'); self.send_header('Cache-Control','no-store'); self.end_headers(); self.wfile.write(data); return
                if route=='/compute/v1/jobs' and self.command=='POST':
                    validation=store.owned('validations',body['validation_id'],workspace)
                    if body.get('installation_id',validation['installation_id'])!=validation['installation_id']: raise ValueError('模型由另一求解器校验，请重新校验后提交')
                    return self.reply(store.submit(workspace,body['validation_id'],body['idempotency_key']),202)
                parts=route.split('/')
                if len(parts)>=5 and parts[1:4]==['compute','v1','jobs']:
                    identity=parts[4]
                    job=store.owned('jobs',identity,workspace)
                    if len(parts)==5 and self.command=='GET': return self.reply(job)
                    if len(parts)==6 and parts[5]=='detail' and self.command=='GET': return self.reply(store.detail(workspace,identity))
                    if len(parts)==6 and parts[5]=='metadata' and self.command=='POST': return self.reply(store.metadata(workspace,identity,body))
                    if len(parts)==6 and parts[5]=='retry' and self.command=='POST': return self.reply(store.retry(workspace,identity,body))
                    if len(parts)==6 and parts[5]=='cancel' and self.command=='POST': return self.reply(store.cancel(workspace,identity))
                    if len(parts)==6 and parts[5]=='results' and self.command=='GET': return self.reply(store.results(workspace,identity))
                    if len(parts)==7 and parts[5]=='frames' and self.command=='GET': return self.reply(store.frame(workspace,identity,int(parts[6])))
                    if len(parts)==7 and parts[5]=='artifacts' and self.command=='GET':
                        name=unquote(parts[6]); manifest=store.results(workspace,identity)
                        if name not in [a['filename'] for a in manifest['artifacts']]: raise ValueError('文件不在当前作业结果清单中')
                        file=Path(job['directory'])/name
                        # Stream native results; never load a multi-GB ODB into RAM.
                        self.send_response(200); self.send_header('Content-Type','application/octet-stream'); self.send_header('Content-Length',str(file.stat().st_size))
                        self.send_header('Access-Control-Allow-Origin','*'); self.send_header('Cache-Control','no-store'); self.end_headers()
                        with file.open('rb') as stream:
                            while chunk:=stream.read(1024*1024): self.wfile.write(chunk)
                        return
                self.reply(dict(error=dict(message='接口不存在')),404)
            except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError): pass
            except SolverIntegrationError as exc:
                self.reply(exc.payload,exc.status or 502)
            except KeyError as exc: self.reply(dict(error=dict(message=str(exc))),404)
            except Exception as exc:
                if self.path.startswith('/solver/v1/'):
                    return self.reply(dict(code='HOST_GATEWAY_FAILURE',message=str(exc),retryable=False),
                                      400 if isinstance(exc,(ValueError,TypeError)) else 500)
                self.reply(dict(error=dict(message=str(exc))),409)
    return Handler

def main():
    ensure_loopback_no_proxy()
    from tianix_adapter_sdk.process_host import guard_service_process
    guard_service_process()
    parser=argparse.ArgumentParser(); parser.add_argument('--port',type=int,default=18788); parser.add_argument('--state-dir',type=Path,required=True)
    parser.add_argument('--upstream',default='http://127.0.0.1:18789'); parser.add_argument('--protected-root',action='append',default=[])
    args=parser.parse_args(); key=os.environ.get('SOLVER_API_KEY','')
    if len(key)<16: raise SystemExit('SOLVER_API_KEY must contain at least 16 characters')
    upstream=normalize_loopback_url(args.upstream)
    upstream_key=os.environ.get('TIANIX_MPM_UPSTREAM_KEY',key)
    store=ComputeStore(args.state_dir,upstream,upstream_key,args.protected_root)
    server=ComputeHTTPServer(('127.0.0.1',args.port),handler(store,key,upstream,upstream_key))
    print(json.dumps(dict(service='tianix-compute',port=server.server_port)),flush=True)
    try: server.serve_forever()
    finally: store.close(); server.server_close()

if __name__=='__main__': main()
