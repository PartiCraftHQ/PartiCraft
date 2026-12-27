"""Complete, dependency-free client for the public /solver/v1 protocol.

No numerical implementation is imported. Native parameters and required
features are transmitted unchanged; the selected service remains authoritative.
"""
from __future__ import annotations

from collections.abc import MutableMapping
from contextlib import contextmanager
import hashlib
from http.client import HTTPConnection, HTTPException
import ipaddress
import json
import os
from pathlib import Path
import re
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit, urlunsplit
from urllib.request import ProxyHandler, Request, build_opener, urlopen
from uuid import uuid4

_LOOPBACK_HOSTS = frozenset({'127.0.0.1', 'localhost', '::1'})
_NO_PROXY_OPENER = build_opener(ProxyHandler({}))
_LOOPBACK_NO_PROXY_TOKENS = ('127.0.0.1', 'localhost', '::1')
_NO_PROXY_SPLIT_RE = re.compile(r'[,;\s]+')


def normalize_loopback_url(raw_url: str) -> str:
    """Rewrite localhost URLs to IPv4 127.0.0.1 so Windows never hits ::1 refusal."""
    text = (raw_url or '').strip()
    if not text:
        return text
    parts = urlsplit(text)
    host = (parts.hostname or '').lower()
    if host != 'localhost':
        return text
    netloc = '127.0.0.1'
    if parts.port is not None:
        netloc = f'127.0.0.1:{parts.port}'
    if parts.username:
        userinfo = parts.username
        if parts.password is not None:
            userinfo = f'{userinfo}:{parts.password}'
        netloc = f'{userinfo}@{netloc}'
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def _parse_port(port_text: str) -> int | None:
    if not port_text or not port_text.isascii() or not port_text.isdigit():
        return None
    port = int(port_text)
    if 1 <= port <= 65535:
        return port
    return None


def _canonical_ipv4(text: str) -> str | None:
    try:
        return str(ipaddress.IPv4Address(text))
    except ValueError:
        return None


def _canonical_ipv6(text: str) -> str | None:
    try:
        return str(ipaddress.IPv6Address(text))
    except ValueError:
        return None


def _is_valid_domain_host(host: str) -> bool:
    leading_dot = host.startswith('.')
    bare = host[1:] if leading_dot else host
    if not bare or bare.startswith('.') or bare.endswith('.') or '..' in bare:
        return False
    labels = bare.split('.')
    all_digits = True
    for label in labels:
        if not label or label.startswith('-') or label.endswith('-'):
            return False
        for ch in label:
            code = ord(ch)
            if code <= 32 or code == 127 or ch in '/\\:?#@[]<>()*\'",;':
                return False
        if not (label.isascii() and label.isdigit()):
            all_digits = False
    if all_digits:
        return False
    return True


def _normalize_no_proxy_token(raw_token: str) -> str | None:
    token = raw_token.strip().strip('\'"')
    if not token:
        return None
    if token == '*':
        return '*'
    for ch in token:
        code = ord(ch)
        if code <= 32 or code == 127 or ch in '<>\\?#@':
            return None

    if '://' in token:
        scheme_part, _, rest = token.partition('://')
        scheme = scheme_part.lower()
        if scheme not in ('all', 'http', 'https') or not rest or rest.rstrip('/').endswith(':'):
            return None
        try:
            parts = urlsplit(f'{scheme}://{rest}')
            port = parts.port
        except ValueError:
            return None
        if parts.path not in ('', '/') or parts.query or parts.fragment or parts.username or parts.password:
            return None
        if port is not None and not (1 <= port <= 65535):
            return None
        raw_host = parts.hostname or ''
        if not raw_host or raw_host == '*':
            return None
        port_suffix = f':{port}' if port is not None else ''
        ipv6_host = _canonical_ipv6(raw_host)
        if ipv6_host is not None:
            return f'{scheme}://[{ipv6_host}]{port_suffix}'
        ipv4_host = _canonical_ipv4(raw_host)
        if ipv4_host is not None:
            return f'{scheme}://{ipv4_host}{port_suffix}'
        wildcard_prefix = ''
        check_host = raw_host
        if raw_host.startswith('*.'):
            wildcard_prefix = '*.'
            check_host = raw_host[2:]
        elif raw_host.startswith('*'):
            wildcard_prefix = '*'
            check_host = raw_host[1:]
        if '*' in check_host or not _is_valid_domain_host(check_host):
            return None
        domain_out = 'localhost' if check_host.lower() == 'localhost' and not wildcard_prefix else check_host
        return f'{scheme}://{wildcard_prefix}{domain_out}{port_suffix}'

    if '/' in token:
        addr_part, _, prefix_part = token.partition('/')
        if addr_part.startswith('[') and addr_part.endswith(']'):
            addr_part = addr_part[1:-1]
        if '%25' in addr_part:
            addr_part = addr_part.replace('%25', '%')
        try:
            net = ipaddress.ip_network(f'{addr_part}/{prefix_part}', strict=False)
        except ValueError:
            return None
        if net.num_addresses == 1:
            return str(net.network_address)
        return None

    if token.startswith('['):
        if token.endswith(']'):
            inner = token[1:-1].strip()
            if '%25' in inner:
                inner = inner.replace('%25', '%')
            return _canonical_ipv6(inner)
        return None

    if '[' in token or ']' in token:
        return None

    bare_ipv6 = _canonical_ipv6(token.replace('%25', '%') if '%25' in token else token)
    if bare_ipv6 is not None:
        return bare_ipv6

    if token.count(':') > 1:
        return None

    if token.startswith('*.'):
        token = token[1:]
    elif token.startswith('*'):
        token = token[1:]
    if not token or '*' in token:
        return None

    host_part = token
    port_suffix = ''
    if ':' in token:
        host_part, _, port_str = token.partition(':')
        port_val = _parse_port(port_str)
        if port_val is None or not host_part:
            return None
        port_suffix = f':{port_val}'

    ipv4_host = _canonical_ipv4(host_part)
    if ipv4_host is not None:
        return f'{ipv4_host}{port_suffix}'

    if not _is_valid_domain_host(host_part):
        return None
    if host_part.lower() == 'localhost':
        return f'localhost{port_suffix}'
    return f'{host_part}{port_suffix}'


def ensure_loopback_no_proxy(env: MutableMapping[str, str] | None = None) -> MutableMapping[str, str]:
    """Sanitize NO_PROXY/no_proxy for URLPattern safety and ensure loopback hosts."""
    target = os.environ if env is None else env
    raw_parts: list[str] = []
    extra_keys: list[str] = []
    for key in list(target.keys()):
        if isinstance(key, str) and key.lower() == 'no_proxy':
            val = target.get(key)
            if isinstance(val, str) and val:
                raw_parts.append(val)
            if key not in ('NO_PROXY', 'no_proxy'):
                extra_keys.append(key)
    for key in extra_keys:
        target.pop(key, None)

    items: list[str] = []
    seen: set[str] = set()
    for part in raw_parts:
        for raw_item in _NO_PROXY_SPLIT_RE.split(part):
            if not raw_item:
                continue
            normalized = _normalize_no_proxy_token(raw_item)
            if normalized is None:
                continue
            dedup_key = normalized.lower()
            if dedup_key not in seen:
                items.append(normalized)
                seen.add(dedup_key)

    for req in _LOOPBACK_NO_PROXY_TOKENS:
        dedup_key = req.lower()
        if dedup_key not in seen:
            items.append(req)
            seen.add(dedup_key)

    merged = ','.join(items)
    target['NO_PROXY'] = merged
    target['no_proxy'] = merged
    return target


class SolverIntegrationError(RuntimeError):
    def __init__(self, status: int | None, payload: dict):
        self.status = status
        self.payload = payload
        error = payload.get('error', payload)
        if not isinstance(error, dict):
            error = {'message': str(error)}
        self.code = str(error.get('code', 'HTTP_ERROR'))
        self.details = error.get('details', {})
        self.retryable = bool(error.get('retryable', False))
        super().__init__(str(error.get('message') or self.code))


def copy_stream_sha256(source, output, *, block_size=256 * 1024):
    """Hash exactly the bytes written, reusing one scratch buffer per transfer."""
    digest = hashlib.sha256()
    buffer = memoryview(bytearray(block_size))
    while count := source.readinto(buffer):
        chunk = buffer[:count]
        if output.write(chunk) != count:
            raise OSError('Incomplete artifact write')
        digest.update(chunk)
    return digest.hexdigest()


_reads = threading.local()


@contextmanager
def result_read_session():
    """Scope a single idle loopback connection to a synchronous reader."""
    previous = getattr(_reads, 'session', None)
    session = _reads.session = _ResultReadSession()
    try:
        yield
    finally:
        _reads.session = previous
        if session.idle is not None:
            session.idle.close()


class _ResultReadSession:
    idle = None

    def open(self, client, route, headers):
        key = (client.base_url, client.workspace_id, client.api_key, client.timeout)
        connection, self.idle = self.idle, None
        if connection is not None and (self.key != key or time.monotonic() >= self.deadline):
            connection.close()
            connection = None
        if connection is None:
            connection = HTTPConnection('127.0.0.1', urlsplit(client.base_url).port, timeout=client.timeout)
        try:
            connection.request('GET', route, headers={
                **headers, 'Connection': 'keep-alive', 'X-Solver-Read-Session': '1',
            })
            response = connection.getresponse()
        except (OSError, HTTPException) as error:
            connection.close()
            raise URLError(error) from error
        except BaseException:
            connection.close()
            raise
        return self._response(connection, response, key)

    @contextmanager
    def _response(self, connection, response, key):
        try:
            with response:
                if response.status != 200:
                    _raise_http_error(response.status, response.read())
                yield response
                # Only the explicitly negotiated, completely consumed response
                # may be reused. Legacy HTTP/1.0 servers need no changes.
                if (response.version == 11 and not response.will_close and response.length == 0
                        and response.isclosed() and response.getheader('Connection', '').lower() == 'keep-alive'
                        and self.idle is None):
                    self.key = key
                    self.deadline = time.monotonic() + 4  # Retire before the service's 5 s idle limit.
                    self.idle = connection
        finally:
            if self.idle is not connection:
                connection.close()


def _raise_http_error(status, raw):
    try:
        payload = json.loads(raw.decode('utf-8'))
    except (ValueError, UnicodeError):
        payload = dict(code='HTTP_ERROR', message=raw.decode('utf-8', errors='replace'), retryable=False)
    if not isinstance(payload, dict):
        payload = dict(code='HTTP_ERROR', message=str(payload), retryable=False)
    raise SolverIntegrationError(status, payload)


def definitely_unsent(error):
    # urllib wraps connect failures. A timeout/reset may follow a complete write.
    import socket
    return isinstance(getattr(error, 'reason', error), (ConnectionRefusedError, socket.gaierror))


def unknown_outcome(method, route, request_id=None):
    details = dict(method=method, route=route.split('?')[0])
    if request_id:
        details['request_id'] = request_id
    return SolverIntegrationError(None, dict(code='REQUEST_OUTCOME_UNKNOWN', retryable=False,
        message='请求可能已执行，结果未知。请先核对服务记录，勿重复提交。', details=details))


def _read_json(response, method, route):
    try:
        return json.loads(response.read().decode('utf-8'))
    except (HTTPException, OSError, ValueError) as error:
        if method != 'GET':
            raise unknown_outcome(method, route) from error
        raise


class SolverIntegrationClient:
    def __init__(self, base_url: str, api_key: str, workspace_id: str | None = None,
                 *, timeout: float = 60, validation_timeout=None, retry_delays=(0.05, 0.15)):
        self.base_url = normalize_loopback_url(base_url).rstrip('/')
        self.api_key = api_key
        self.workspace_id = workspace_id or ''
        self.timeout = timeout
        self.validation_timeout = timeout if validation_timeout is None else validation_timeout
        self.retry_delays = list(retry_delays)

    def _open(self, method, route, *, data=None, workspace_id=None, headers=None):
        if not route.startswith('/solver/v1/'):
            raise ValueError('公共求解客户端仅接受 /solver/v1 路径。')
        request_headers = {'Authorization': 'Bearer ' + self.api_key}
        workspace = self.workspace_id if workspace_id is None else workspace_id
        if workspace:
            request_headers['X-Workspace-Id'] = workspace
        request_headers.update(headers or {})
        timeout = self.validation_timeout if method == 'POST' and route == '/solver/v1/validations' else self.timeout
        target_url = self.base_url + route
        parsed = urlsplit(target_url)
        host = (parsed.hostname or '').lower()
        is_loopback = host in _LOOPBACK_HOSTS
        session = getattr(_reads, 'session', None)
        session_get = (
            session is not None and method == 'GET' and data is None and workspace_id is None
            and not headers and re.fullmatch(r'http://127\.0\.0\.1:[0-9]+', self.base_url)
            and re.fullmatch(r'/solver/v1/(?:jobs/[^/?]+/results(?:\?revision=[^&]*)?|artifacts/[^/?]+/content)', route)
        )
        can_retry = method == 'GET' and is_loopback and parsed.port not in (1, 9) and (
            data is None or isinstance(data, (bytes, bytearray)) or hasattr(data, 'seek')
        )
        delays = list(self.retry_delays) if can_retry else []
        last_url_error = None
        for attempt in range(len(delays) + 1):
            if attempt > 0 and hasattr(data, 'seek'):
                try:
                    data.seek(0)
                except OSError:
                    break
            try:
                if session_get:
                    return session.open(self, route, request_headers)
                request = Request(target_url, data=data, method=method, headers=dict(request_headers))
                if is_loopback:
                    return _NO_PROXY_OPENER.open(request, timeout=timeout)
                return urlopen(request, timeout=timeout)
            except HTTPError as error:
                try:
                    body = error.read()
                except (OSError, HTTPException) as interrupted:
                    if method != 'GET':
                        raise unknown_outcome(method, route) from interrupted
                    raise
                _raise_http_error(error.code, body)
            except (OSError, HTTPException) as error:
                if method != 'GET' and not definitely_unsent(error):
                    raise unknown_outcome(method, route) from error
                last_url_error = error
                if attempt < len(delays):
                    time.sleep(delays[attempt])
                    continue
                reason = getattr(error, 'reason', error)
                raise SolverIntegrationError(None, dict(code='SERVICE_UNAVAILABLE',
                    message='无法连接已选择的求解服务。', retryable=True,
                    details={'reason': str(reason)})) from error
        reason = getattr(last_url_error, 'reason', last_url_error or 'unavailable')
        raise SolverIntegrationError(None, dict(code='SERVICE_UNAVAILABLE',
            message='无法连接已选择的求解服务。', retryable=True,
            details={'reason': str(reason)}))

    def call(self, method: str, route: str, payload=None, workspace_id=None, *, headers=None):
        data = None if payload is None else json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8')
        extra = dict(headers or {})
        if data is not None:
            extra.update({'Content-Type': 'application/json; charset=utf-8', 'Content-Length': str(len(data))})
        with self._open(method, route, data=data, workspace_id=workspace_id, headers=extra) as response:
            return _read_json(response, method, route)

    def protocol(self):
        return self.call('GET', '/solver/v1/protocol', workspace_id='')

    def solvers(self):
        return self.call('GET', '/solver/v1/solvers', workspace_id='')

    def profile(
        self,
        *,
        section: str | None = None,
        sections: str | None = None,
        view: str | None = None,
    ):
        params: dict[str, str] = {}
        if section:
            params['section'] = str(section)
        if sections:
            params['sections'] = str(sections)
        if view:
            params['view'] = str(view)
        suffix = ('?' + urlencode(params)) if params else ''
        return self.call('GET', '/solver/v1/profile' + suffix, workspace_id='')

    def register_workspace(self, directory: Path, display_name: str | None = None):
        root = Path(directory).resolve()
        response = self.call('POST', '/solver/v1/workspaces',
            dict(display_name=display_name or root.name, local_directory=str(root)), workspace_id='')
        self.workspace_id = response['workspace_id']
        return response

    def upload_artifact(self, source: Path | bytes, name: str | None = None,
                        role: str = 'input', media_type: str = 'application/octet-stream'):
        path = Path(source) if not isinstance(source, bytes) else None
        filename = name or (path.name if path else 'asset.bin')
        if not filename or '/' in filename or '\\' in filename:
            raise ValueError('资产名称只能包含文件名，不能选择服务器路径。')
        size = path.stat().st_size if path else len(source)
        headers = {'Content-Length': str(size), 'Content-Type': 'application/octet-stream',
                   'X-Artifact-Name': quote(filename, safe=''),
                   'X-Artifact-Media-Type': media_type, 'X-Artifact-Role': role}
        if path:
            with path.open('rb') as stream:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
                stream.seek(0)
                with self._open('POST', '/solver/v1/artifacts', data=stream, headers=headers) as response:
                    record = _read_json(response, 'POST', '/solver/v1/artifacts')
        else:
            digest = hashlib.sha256(source).hexdigest()
            with self._open('POST', '/solver/v1/artifacts', data=source, headers=headers) as response:
                record = _read_json(response, 'POST', '/solver/v1/artifacts')
        if record.get('sha256') != digest or record.get('size_bytes') != size:
            raise ValueError('上传资产的服务端摘要或大小与实际来源不一致。')
        return record

    def artifact(self, artifact_id: str):
        return self.call('GET', '/solver/v1/artifacts/' + quote(artifact_id, safe=''))

    def artifact_content(self, artifact_id: str, sha256: str | None = None) -> bytes:
        with self._open('GET', '/solver/v1/artifacts/' + quote(artifact_id, safe='') + '/content') as response:
            content = response.read()
            if sha256 is not None and hashlib.sha256(content).hexdigest() != sha256:
                raise ValueError('求解资产字节摘要不匹配，未使用该内容。')
        return content

    def artifact_json(self, reference: dict):
        return json.loads(self.artifact_content(reference['artifact_id'], reference.get('sha256')).decode('utf-8'))

    def download_artifact(self, artifact_id: str, destination: Path, sha256: str | None = None):
        from .workspace import _RETRY_DELAYS_S, is_transient_fs_error, path_lock

        destination = Path(destination)
        lock = path_lock(destination)
        with lock:
            destination.parent.mkdir(parents=True, exist_ok=True)
            temporary = destination.with_name(destination.name + '.' + str(os.getpid()) + '.' + uuid4().hex + '.part')
            expected = sha256 or self.artifact(artifact_id)['sha256']
            try:
                with self._open('GET', '/solver/v1/artifacts/' + quote(artifact_id, safe='') + '/content') as response:
                    with temporary.open('wb') as stream:
                        digest = copy_stream_sha256(response, stream, block_size=64 * 1024)
                    if getattr(response, 'length', None) or digest != expected:
                        raise ValueError('求解资产字节摘要不匹配，未覆盖目标文件。')
                max_retries = len(_RETRY_DELAYS_S)
                for attempt in range(max_retries + 1):
                    try:
                        os.replace(temporary, destination)
                        break
                    except OSError as exc:
                        if not is_transient_fs_error(exc) or attempt >= max_retries:
                            raise
                        time.sleep(_RETRY_DELAYS_S[attempt])
                return destination
            finally:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    def validate(self, envelope: dict):
        request_id = uuid4().hex
        route = '/solver/v1/validations'
        workspace = self.workspace_id or envelope.get('workspace_id')
        try:
            return self.call('POST', route, envelope, workspace_id=workspace,
                             headers={'X-Validation-Request-Id': request_id})
        except SolverIntegrationError as error:
            if error.code != 'REQUEST_OUTCOME_UNKNOWN':
                raise
        # Even an absent record (legacy service, restart, registration race)
        # does not establish that the POST was never executed.
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline:
            try:
                result = self.call('GET', '/solver/v1/validation-requests/' + request_id,
                                   workspace_id=workspace)
            except SolverIntegrationError as error:
                if error.status not in (None, 404, 410) and error.code not in ('SOLVER_SERVICE_UNAVAILABLE', 'SERVICE_UNAVAILABLE'):
                    raise
                break
            except (HTTPException, OSError, ValueError):
                break
            status = result.get('status') if isinstance(result, dict) else None
            if status in ('valid', 'invalid'):
                return result
            if status != 'running':
                break
            time.sleep(1)
        raise unknown_outcome('POST', route, request_id)

    def udf_selftest(self, payload: dict):
        return self.call('POST', '/solver/v1/udf-selftests', payload)

    def submit(self, validation_id: str, idempotency_key: str, title: str | None = None):
        payload = dict(protocol_version='1.0.0', workspace_id=self.workspace_id,
                       validation_id=validation_id, idempotency_key=idempotency_key)
        headers = {'X-Job-Title': quote(title, safe='')} if title else {}
        return self.call('POST', '/solver/v1/jobs', payload, headers=headers)

    def job(self, job_id: str):
        return self.call('GET', '/solver/v1/jobs/' + quote(job_id, safe=''))

    def command(self, job_id: str, command: str = 'cancel', parameters: dict | None = None,
                required_features: list[str] | None = None):
        return self.call('POST', '/solver/v1/jobs/' + quote(job_id, safe='') + '/commands',
                         dict(command=command, parameters={} if parameters is None else parameters,
                              required_features=[] if required_features is None else required_features))

    def events(self, job_id: str, after_seq: int = 0, limit: int = 100):
        query = urlencode(dict(after_seq=after_seq, limit=limit))
        return self.call('GET', '/solver/v1/jobs/' + quote(job_id, safe='') + '/events?' + query)

    def results(self, job_id: str, revision: str | None = None):
        suffix = '?' + urlencode(dict(revision=revision)) if revision else ''
        return self.call('GET', '/solver/v1/jobs/' + quote(job_id, safe='') + '/results' + suffix)

    def preview(self, job_id: str, payload: dict):
        return self.call('POST', '/solver/v1/jobs/' + quote(job_id, safe='') + '/previews', payload)
