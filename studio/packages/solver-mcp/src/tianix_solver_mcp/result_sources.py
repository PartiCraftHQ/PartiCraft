"""Authenticated, immutable historical result references, separate from jobs.

No workspace is registered and no validation, submission or CAD binding is
imported. The ordinary public reader and native cache retain their own roles.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import threading

from tianix_solver_sdk.client import SolverApiClient
from tianix_solver_sdk.integration import SolverIntegrationClient
from tianix_solver_sdk.workspace import atomic_bytes, atomic_json, contained


def _read(path):
    return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}


def _base(root):
    return Path(root) / '.particraft' / 'result-sources'


def _path(root, job_id):
    return _base(root) / (hashlib.sha256(job_id.encode()).hexdigest() + '.json')


def _digest(value):
    return isinstance(value, str) and len(value) == 64 and all(c in '0123456789abcdef' for c in value)


def check_revision(revision):
    # Paginated public result readers can expose opaque (non-SHA) revisions.
    if revision is not None and (not isinstance(revision, str) or not revision.strip()):
        raise ValueError('结果清单缺少有效的版本标识。')


def read_manifest(client, job_id, revision=None, *, workspace_id=None):
    """Check the public response before any cache, workflow or view publication."""
    check_revision(revision)
    workspace = getattr(client, 'workspace_id', None)
    if workspace_id and workspace and workspace_id != workspace:
        raise ValueError('求解客户端与作业工作区不一致。')
    workspace = workspace_id or workspace
    value = client.results(job_id, revision=revision) if revision is not None else client.results(job_id)
    if (not isinstance(value, dict) or value.get('job_id') != job_id
            or (workspace and value.get('workspace_id', workspace) != workspace)):
        raise ValueError('结果清单的作业或工作区身份与请求不一致。')
    if revision is not None and value.get('revision') != revision:
        raise ValueError('结果清单版本已变化，未替换请求版本。')
    return value


class PinnedResults:
    """One authenticated response for all readers of an owned job in this request."""
    def __init__(self, client, job_id, revision, workspace_id=None):
        self.client = client
        self.manifest = read_manifest(client, job_id, revision, workspace_id=workspace_id)
        self.view_guard = None

    def results(self, job_id, revision=None):
        if job_id != self.manifest['job_id'] or (revision is not None and revision != self.manifest['revision']):
            raise ValueError('同一结果请求不能切换作业或版本。')
        return self.manifest

    def __getattr__(self, name):
        return getattr(self.client, name)


def _identity(value):
    return {k: value.get(k) for k in ('id', 'version', 'build')}


def _validate_manifest(manifest, source):
    provenance = manifest.get('provenance') or {}
    if (manifest.get('job_id') != source['job_id'] or manifest.get('revision') != source['manifest_revision']
            or manifest.get('workspace_id', source['workspace_id']) != source['workspace_id']
            or _identity(provenance.get('solver') or {}) != _identity(source['solver'])
            or provenance.get('profile') != source['profile']
            or provenance.get('input_digest') != source['input_digest']):
        raise ValueError('历史结果清单与已核对的作业、版本或输入来源不一致，未换用当前求解器身份。')
    return manifest


def _local_results(detail, job_id):
    """Only the authenticated host's actual result directory can be reused."""
    workspace, results = detail.get('workspace_path'), detail.get('result_path')
    if not workspace or not results or '/' in job_id or '\\' in job_id:
        return None
    workspace, results = Path(workspace).resolve(), Path(results).resolve()
    expected = (workspace / 'results' / job_id).resolve()
    return results if results == expected and results.is_relative_to(workspace) else None


def _stamp(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _file_identity(stat):
    # Windows stat(path) and fstat(handle) can expose different ctime values
    # for the same unchanged file. Compare the common identity/data fields,
    # while preserving the complete ctime-inclusive stamp within each domain.
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


class ResultReader:
    """Only result-read transport; never exposes submit/command/validation."""
    def __init__(self, client, source, manifest=None, local_results=None):
        self._client, self.source = client, source
        self.workspace_id = source['workspace_id']
        self._artifacts = {a['artifact_id']: a for a in (manifest or {}).get('artifacts', [])}
        self._local_results = local_results
        self._verified = {}
        self._cache_lock = threading.Lock()

    def local_artifact_location(self, reference):
        """Locate a frozen owned original without scanning other time frames.

        This is metadata only. The selected-frame CPU reader must verify SHA
        before reading; this method does not attest to the file's contents.
        """
        key, checksum = reference.get('artifact_id'), reference.get('sha256')
        metadata = self._artifacts.get(key)
        if (self._local_results is None or not metadata or self.source.get('job_status') != 'succeeded'
                or not _digest(checksum) or metadata.get('sha256') != checksum
                or not isinstance(key, str) or key in ('.', '..') or '/' in key or '\\' in key):
            return None
        basename = str(metadata.get('display_name') or metadata.get('name') or key).replace('\\', '/').rsplit('/', 1)[-1]
        if basename in ('', '.', '..'): return None
        path = (self._local_results / key / basename).resolve()
        if not path.is_relative_to(self._local_results): return None
        return path

    def local_artifact(self, reference):
        """Reuse public SHA-matching bytes in place; never mutate source files."""
        key, digest = reference.get('artifact_id'), reference.get('sha256')
        metadata = self._artifacts.get(key)
        if (self._local_results is None or not metadata or metadata.get('sha256') != digest
                or self.source.get('job_status') != 'succeeded'
                or not _digest(digest) or not isinstance(key, str) or '/' in key or '\\' in key
                or isinstance(metadata.get('size_bytes'), bool) or not isinstance(metadata.get('size_bytes'), int)
                or metadata['size_bytes'] < 0
                or (reference.get('size_bytes') is not None and reference['size_bytes'] != metadata['size_bytes'])):
            return None
        basename = str(metadata.get('display_name') or metadata.get('name') or key).replace('\\', '/').rsplit('/', 1)[-1]
        if key in ('.', '..') or basename in ('', '.', '..'):
            return None
        path = (self._local_results / key / basename).resolve()
        if not path.is_relative_to(self._local_results):
            return None
        with self._cache_lock:
            try:
                before = path.stat()
                if not path.is_file() or (metadata.get('size_bytes') is not None and before.st_size != metadata['size_bytes']):
                    return None
                signature = _stamp(before)
                with path.open('rb') as stream:
                    opened = os.fstat(stream.fileno())
                    handle_signature = _stamp(opened)
                    if _file_identity(opened) != _file_identity(before):
                        return None
                    verified_signature = (signature, handle_signature)
                    actual = digest if self._verified.get((key, digest)) == verified_signature else hashlib.file_digest(stream, 'sha256').hexdigest()
                    if _stamp(os.fstat(stream.fileno())) != handle_signature:
                        return None
                if actual != digest or _stamp(path.stat()) != signature:
                    return None
                self._verified[(key, digest)] = verified_signature
                return path
            except OSError:
                return None

    def _job(self, job_id):
        if job_id != self.source['job_id']:
            raise ValueError('结果读取引用与作业身份不一致。')

    def results(self, job_id, revision=None):
        self._job(job_id)
        if revision is not None and revision != self.source['manifest_revision']:
            raise ValueError('结果读取请求与已授权的冻结版本不一致。')
        return _validate_manifest(self._client.results(job_id, revision=self.source['manifest_revision']), self.source)

    def job(self, job_id):
        self._job(job_id)
        job = self._client.job(job_id)
        if (job.get('job_id') != job_id
                or _identity(job.get('solver') or {}) != _identity(self.source['solver'])
                or job.get('input_digest') != self.source['input_digest']):
            raise ValueError('公共作业的冻结身份或输入摘要已变化。')
        return job

    def events(self, job_id, *args):
        self._job(job_id)
        return self._client.events(job_id, *args)

    def preview(self, job_id, payload):
        self._job(job_id)
        return self._client.preview(job_id, payload)

    def protocol(self):
        return self._client.protocol()

    def artifact(self, key):
        return self._client.artifact(key)

    def artifact_content(self, key, sha256=None):
        return self._client.artifact_content(key, sha256)

    def artifact_json(self, reference):
        return self._client.artifact_json(reference)

    def download_artifact(self, key, destination, sha256=None):
        return self._client.download_artifact(key, destination, sha256)


def selected(root):
    return _read(_base(root) / 'current.json').get('job_id')


def local_original_reader(client, manifest):
    """Locate current SDK originals through the same authenticated host ledger.

    Metadata lookup does not download or decode any time frame. Each selected
    original is still SHA checked by the isolated CPU reader before use.
    """
    if isinstance(client, PinnedResults):
        client = client.client
    if not isinstance(client, SolverIntegrationClient): return None
    management = SolverApiClient(client.base_url, client.api_key)
    management.workspace_id = client.workspace_id
    detail = management.job_detail(manifest['job_id'])
    public = detail.get('public_job') or {}
    provenance = manifest.get('provenance') or {}
    if (detail.get('protocol') != 'tianix-solver-integration/1.0.0'
            or public.get('job_id') != manifest['job_id'] or public.get('status') != 'succeeded'
            or public.get('workspace_id') != client.workspace_id
            or _identity(public.get('solver') or {}) != _identity(provenance.get('solver') or {})
            or public.get('input_digest') != provenance.get('input_digest')):
        raise ValueError('全量结果原始资产与已认证作业来源不一致。')
    root = _local_results(detail, manifest['job_id'])
    if root is None: return None
    return ResultReader(client, dict(job_id=manifest['job_id'], workspace_id=client.workspace_id,
                                    job_status='succeeded'), manifest, root)


def open_reference(root, args):
    """Resolve only the requested job, with optional real attached manifest."""
    job_id = args.get('job_id', 'current')
    expected_revision = args.get('manifest_revision')
    check_revision(expected_revision)
    attachment = None
    attached = None
    captured = args.get('_attached_bytes')
    if args.get('manifest_path'):
        path = contained(Path(root), args['manifest_path'])
        if captured is not None:
            if (not isinstance(captured, bytes)
                    or path != _base(root) / 'attachments' / (hashlib.sha256(captured).hexdigest() + '.json')):
                raise ValueError('授权附件与冻结路径不一致。')
            raw = captured
        else:
            raw = path.read_bytes()
        attached = json.loads(raw.decode('utf-8-sig'))
        if not isinstance(attached, dict) or not _digest(attached.get('revision')):
            raise ValueError('附件缺少可核验的清单版本。')
        if job_id != 'current' and job_id != attached.get('job_id'):
            raise ValueError('所引用附件与作业ID不一致。')
        job_id = attached.get('job_id')
        if expected_revision and expected_revision != attached.get('revision'):
            raise ValueError('所引用附件与结果版本不一致。')
        expected_revision = attached.get('revision')
        attachment = dict(path=str(path), sha256=hashlib.sha256(raw).hexdigest())
    if job_id == 'current':
        job_id = selected(root)
    if not isinstance(job_id, str) or not job_id.strip():
        raise ValueError('请引用已有公共作业ID或结果清单附件；读取历史结果无需提交计算。')
    previous = _read(_path(root, job_id))
    if expected_revision is None and previous.get('job_id') == job_id:
        expected_revision = previous.get('manifest_revision')
    if expected_revision is not None and not _digest(expected_revision):
        raise ValueError('结果清单缺少有效的版本摘要。')
    base_url = os.environ.get('SOLVER_API_URL', 'http://127.0.0.1:18788')
    token = os.environ.get('SOLVER_API_KEY', '')
    # An empty header is intentional: the authenticated host ledger resolves
    # the job's real workspace, never the new conversation's workspace.
    detail = SolverApiClient(base_url, token).job_detail(job_id)
    public = detail.get('public_job') or {}
    workspace = public.get('workspace_id') or detail.get('workspace_id')
    if (detail.get('protocol') != 'tianix-solver-integration/1.0.0'
            or public.get('job_id') != job_id or not workspace
            or args.get('workspace_id', workspace) != workspace):
        raise ValueError('该作业没有可核验的公共协议来源；未用旧格式或当前CAD替代。')
    client = SolverIntegrationClient(base_url, token, workspace)
    job = client.job(job_id)
    if (job.get('job_id') != job_id or job.get('status') != 'succeeded'
            or job.get('workspace_id', workspace) != workspace
            or _identity(job.get('solver') or {}) != _identity(public.get('solver') or {})
            or job.get('input_digest') != public.get('input_digest')):
        raise ValueError('历史作业尚无已完成结果，或公共台账与作业身份不一致。')
    manifest = read_manifest(client, job_id, expected_revision, workspace_id=workspace)
    provenance = manifest.get('provenance') or {}
    profile = provenance.get('profile') or {}
    solver = provenance.get('solver') or {}
    if (not _digest(manifest.get('revision')) or not all(solver.get(k) for k in ('id', 'version', 'build'))
            or not all(profile.get(k) for k in ('id', 'version')) or not _digest(profile.get('schema_sha256'))
            or not _digest(job.get('input_digest'))):
        raise ValueError('历史结果缺少冻结求解器、profile或输入摘要；未冒用当前版本。')
    if _identity(solver) != _identity(job.get('solver') or {}):
        raise ValueError('结果清单与公共作业的真实求解器身份不一致。')
    source = dict(schema='particraft-readonly-result-source/v1', read_only=True,
                  job_id=job_id, job_status=job['status'], workspace_id=workspace, solver=solver, profile=profile,
                  input_digest=job['input_digest'], manifest_revision=manifest['revision'],
                  title=detail.get('title'), geometry_association='unbound', attachment=attachment)
    _validate_manifest(manifest, source)
    if attached is not None:
        _validate_manifest(attached, source)
    if expected_revision and source['manifest_revision'] != expected_revision:
        raise ValueError('公共服务返回了另一版本的结果清单。')
    # Verify the frozen input through its public immutable asset, independently
    # of the new chat's defaults, current profile or unrelated CAD state.
    reference = detail.get('resolved_input') or {}
    if reference.get('sha256') != source['input_digest'] or not reference.get('artifact_id'):
        raise ValueError('历史作业没有与输入摘要匹配的公开冻结输入引用。')
    frozen = client.artifact_json(reference)
    if frozen.get('profile') != profile or _identity(frozen.get('solver') or {}) != _identity(solver):
        raise ValueError('历史清单与冻结输入的求解器或profile不一致。')
    if attachment and captured is not None:
        atomic_bytes(Path(attachment['path']), captured)
    path = _path(root, job_id)
    source['manifest_path'] = str(path.with_suffix('.manifest.json'))
    atomic_json(Path(source['manifest_path']), manifest)
    atomic_json(path, source)
    atomic_json(_base(root) / 'current.json', dict(job_id=job_id))
    return ResultReader(client, source, manifest, _local_results(detail, job_id)), source
