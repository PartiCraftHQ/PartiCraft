"""Native CAD process/task receipt and workspace I/O utilities.

This module provides atomic workspace JSON I/O, process incarnation proofs,
and task receipt projections without bundling an external desktop CAD kernel.
"""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import time
import hashlib
import shutil
import xml.etree.ElementTree as ET
from contextlib import contextmanager
import importlib.util
from pathlib import Path
from uuid import uuid4


class NativeCaptureError(ValueError):
    """Keep the native refusal readable and machine-readable through MCP."""
    code = 'NATIVE_CAPTURE_FAILED'

    def __init__(self, message: str, *, reason=None, receipt_path: Path):
        super().__init__(message)
        self.details = dict(receipt_path=str(receipt_path))
        if isinstance(reason, str) and reason:
            self.reason = reason
            self.details['reason'] = reason
            condition = {'pane_collapsed': 'expand_model_panel', 'owner_minimized': 'restore_owner_window',
                         'viewport_unavailable': 'matching_host_ack', 'superseded': 'query_current_request'}.get(reason)
            if condition:
                self.details.update(wait_condition=condition, max_wait_seconds=8)


class NativeCapacityUnavailable(ValueError):
    """A recoverable admission wait, not a failed CAD installation."""
    code = 'native_gui_capacity'


import copy
import errno
import threading

_NG_LOCKS_GUARD = threading.Lock()
_NG_PATH_LOCKS: dict[str, threading.RLock] = {}
_NG_RETRY_DELAYS_S = (0.005, 0.01, 0.015, 0.025, 0.04, 0.06, 0.08, 0.11, 0.15, 0.20, 0.25, 0.25)


def _ng_path_lock(path: Path | str) -> threading.RLock:
    raw = os.fspath(path)
    if raw.startswith('\\\\?\\UNC\\'):
        raw = '\\\\' + raw[8:]
    elif raw.startswith('\\\\?\\'):
        raw = raw[4:]
    key = os.path.normcase(os.path.abspath(raw))
    with _NG_LOCKS_GUARD:
        lock = _NG_PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _NG_PATH_LOCKS[key] = lock
        return lock


def _is_transient_ng_io(exc: BaseException) -> bool:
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


def fs_path(path: Path | str) -> Path:
    raw = os.fspath(path)
    if raw.startswith('\\\\?\\UNC\\'):
        raw = '\\\\' + raw[8:]
    elif raw.startswith('\\\\?\\'):
        raw = raw[4:]
    raw = os.path.abspath(raw)
    if os.name == 'nt' and len(raw) >= 235:
        raw = ('\\\\?\\UNC\\' + raw[2:]) if raw.startswith('\\\\') else ('\\\\?\\' + raw)
    return Path(raw)


def atomic_json(path: Path, value: dict):
    target = fs_path(path)
    lock = _ng_path_lock(path)
    max_retries = len(_NG_RETRY_DELAYS_S)
    with lock:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = fs_path(
            Path(path).with_name(f"{Path(path).name}.{os.getpid()}.{uuid4().hex[:10]}.tmp")
        )
        try:
            temporary.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
            for attempt in range(max_retries + 1):
                try:
                    os.replace(temporary, target)
                    return
                except OSError as exc:
                    if not _is_transient_ng_io(exc) or attempt >= max_retries:
                        raise
                    time.sleep(_NG_RETRY_DELAYS_S[attempt])
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def read_json(path: Path, fallback=None):
    target = fs_path(path)
    lock = _ng_path_lock(path)
    max_retries = len(_NG_RETRY_DELAYS_S)
    with lock:
        for attempt in range(max_retries + 1):
            try:
                return json.loads(target.read_text(encoding='utf-8'))
            except FileNotFoundError:
                return copy.deepcopy(fallback) if fallback is not None else {}
            except OSError as error:
                if _is_transient_ng_io(error) and attempt < max_retries:
                    time.sleep(_NG_RETRY_DELAYS_S[attempt])
                    continue
                return copy.deepcopy(fallback) if fallback is not None else {}
            except ValueError:
                if attempt < 3:
                    time.sleep(_NG_RETRY_DELAYS_S[attempt])
                    continue
                return copy.deepcopy(fallback) if fallback is not None else {}
    return copy.deepcopy(fallback) if fallback is not None else {}


def runtime_root() -> Path:
    configured = os.environ.get('PARTICRAFT_RUNTIME_ROOT')
    if configured:
        return Path(configured).resolve()
    # Both the source checkout and the packaged, isolated Python are supported.
    executable = Path(sys.executable).resolve()
    if executable.parent.name == 'python':
        return executable.parent.parent
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / '.local' / 'runtime').is_dir():
            return parent / '.local' / 'runtime'
    raise RuntimeError('找不到几何运行环境，请运行几何环境准备脚本。')


def native_data_root() -> Path:
    """Keep settings, process admission and worker state in this app profile."""
    configured = os.environ.get('TIANIX_DATA_DIR')
    agent_root = os.environ.get('PARTICRAFT_PATH_ROOT')
    if configured:
        data = Path(configured)
    elif agent_root:
        # Studio always sets the Agent root to <dataRoot>/agent, including in
        # portable installations and isolated desktop acceptance instances.
        data = Path(agent_root).parent
    else:
        data = runtime_root().parent / 'data'
    return data.resolve() / 'native-geometry'


def paths(root: Path) -> Path:
    return root.resolve() / '.particraft' / 'geometry'


def provider_paths(root: Path, provider: str | None = None) -> Path:
    provider = provider or read_json(paths(root) / 'current.json').get('provider', 'native')
    import hashlib
    name = re.sub(r'[^a-zA-Z0-9_-]', '_', provider)[:60]
    return paths(root) / 'providers' / (name + '-' + hashlib.sha256(provider.encode()).hexdigest()[:8])


def process_alive(pid: int | None) -> bool:
    if not pid:
        return False
    if os.name == 'nt':
        import ctypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        handle = kernel.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return False
        code = ctypes.c_ulong()
        kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        alive = bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
        kernel.CloseHandle(handle)
        return alive
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError):
        return False


def process_identity(pid: int | None) -> dict | None:
    """Read an OS process incarnation, never signal it or spawn a shell.

    A PID alone is reusable. In particular, a saved CAD receipt may otherwise
    adopt an unrelated desktop/helper process after reboot.
    """
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                    wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        kernel.GetProcessTimes.argtypes = [wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return None
        try:
            code = wintypes.DWORD()
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:
                return None
            size = wintypes.DWORD(32768)
            image = ctypes.create_unicode_buffer(size.value)
            created, exited, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
            if (not kernel.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(size))
                    or not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                                  ctypes.byref(kernel_time), ctypes.byref(user_time))):
                return None
            ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
            return dict(executable=str(Path(image.value).resolve()), created_token=str(ticks),
                        created_at=ticks / 10_000_000 - 11_644_473_600)
        finally:
            kernel.CloseHandle(handle)
    if sys.platform.startswith('linux'):
        try:
            proc = Path('/proc') / str(pid)
            stat = (proc / 'stat').read_text()
            # The command name can contain spaces and parentheses.
            fields = stat[stat.rfind(')') + 2:].split()
            if fields[0] in ('Z', 'X'):
                return None
            start_ticks = int(fields[19])
            boot = next(int(line.split()[1]) for line in Path('/proc/stat').read_text().splitlines()
                        if line.startswith('btime '))
            return dict(executable=str((proc / 'exe').resolve(strict=True)),
                        created_token=str(start_ticks),
                        created_at=boot + start_ticks / os.sysconf('SC_CLK_TCK'))
        except (OSError, ValueError, IndexError, StopIteration):
            return None
    # Unsupported platforms must not treat a reusable PID as proof of CAD.
    return None


def engine_process_alive(state: dict, spec: dict | None = None) -> bool:
    """Match the managed provider executable and the recorded incarnation."""
    if not isinstance(state, dict):
        return False
    if spec is None:
        spec = providers().get(state.get('provider'))
    if not spec or not spec.get('command'):
        return False
    if state.get('runtime_id'):
        try:
            if (not state.get('runtime_base')
                    or not _managed_runtime_matches(state, spec)):
                return False
        except (OSError, ValueError, TypeError):
            return False
    identity = process_identity(state.get('pid'))
    if not identity:
        return False
    try:
        executable = Path(spec['command'])
        if state.get('graphics_backend') == 'software':
            layout = state.get('graphics_layout')
            if not isinstance(layout, str) or not re.fullmatch(r'software-[0-9a-f]{20}', layout):
                return False
            executable = native_data_root() / 'graphics' / layout / 'bin' / executable.name
        expected = os.path.normcase(str(executable.resolve()))
        actual = os.path.normcase(str(Path(identity['executable']).resolve()))
        if expected != actual:
            return False
        recorded = state.get('process_identity')
        if recorded:
            return (recorded.get('created_token') == identity['created_token']
                    and os.path.normcase(str(Path(recorded.get('executable', '')).resolve())) == actual)
        # Upgrade receipts from before process identities were recorded. Only
        # the matching executable created at the recorded launch is adoptable;
        # a later native process using the same PID is a different session.
        started = state.get('started_at')
        return (isinstance(started, (int, float)) and math.isfinite(started)
                and -2 <= started - identity['created_at'] <= 30)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def providers() -> dict:
    base = runtime_root()
    registry = read_json(base / 'geometry-providers.json')
    if not isinstance(registry, dict):
        registry = {}
    for provider in registry.values():
        if isinstance(provider, dict):
            cmd = provider.get('command')
            brg = provider.get('bridge')
            provider['available'] = bool(cmd and brg and Path(cmd).is_file() and Path(brg).is_file())
    return registry


def mesh_topology_report(points, faces) -> dict:
    """Inspect actual connectivity; volumes use a centered float64 sum.

    This is a receipt calculation, not a mesher or an automatic repair policy.
    Native self-intersection/manifold checks are additional delivery evidence.
    """
    from collections import Counter, defaultdict
    points = [tuple(float(v) for v in p) for p in points]
    faces = [tuple(f) for f in faces]
    if not points or not faces or any(len(p) != 3 or not all(math.isfinite(v) for v in p) for p in points):
        raise ValueError('Mesh needs finite 3D points and triangles.')
    if any(len(f) != 3 or any(not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < len(points) for i in f) for f in faces):
        raise ValueError('Triangle connectivity contains an invalid vertex index.')
    edges, incident = defaultdict(list), defaultdict(set)
    degenerate = 0
    for index, face in enumerate(faces):
        a, b, c = (points[i] for i in face)
        u, v = [b[i] - a[i] for i in range(3)], [c[i] - a[i] for i in range(3)]
        cross = [u[1]*v[2]-u[2]*v[1], u[2]*v[0]-u[0]*v[2], u[0]*v[1]-u[1]*v[0]]
        degenerate += len(set(face)) != 3 or not any(cross)
        for vertex in face:
            incident[vertex].add(index)
        for a, b in zip(face, face[1:] + face[:1]):
            edges[tuple(sorted((a, b)))].append((index, 1 if a < b else -1))
    adjacency = [set() for _ in faces]
    vertex_links = defaultdict(lambda: defaultdict(set))
    for (a, b), uses in edges.items():
        for index, _ in uses:
            neighbours = {other for other, _ in uses if other != index}
            adjacency[index].update(neighbours)
            for vertex in (a, b):
                vertex_links[vertex][index].update(neighbours)
    def connected(seed, allowed, links):
        seen, pending = set(), [seed]
        while pending:
            item = pending.pop()
            if item not in seen:
                seen.add(item)
                pending.extend((links[item] & allowed) - seen)
        return seen
    nonmanifold_vertices = sum(len(connected(next(iter(items)), items, vertex_links[v])) != len(items)
                               for v, items in incident.items())
    components, remaining = [], set(range(len(faces)))
    while remaining:
        component = connected(next(iter(remaining)), remaining, adjacency)
        remaining.difference_update(component)
        components.append(component)
    lower = [min(p[i] for p in points) for i in range(3)]
    upper = [max(p[i] for p in points) for i in range(3)]
    volumes = []
    for component in components:
        # Center each shell independently, also when an assembly contains very
        # small bodies far apart. Open-shell signed volumes are diagnostic only.
        indices = {i for face in component for i in faces[face]}
        center = [(min(points[i][axis] for i in indices) + max(points[i][axis] for i in indices))/2
                  for axis in range(3)]
        centered = {i: tuple(points[i][axis] - center[axis] for axis in range(3)) for i in indices}
        def six_volume(index):
            (ax, ay, az), (bx, by, bz), (cx, cy, cz) = [centered[i] for i in faces[index]]
            return ax*(by*cz-bz*cy) + ay*(bz*cx-bx*cz) + az*(bx*cy-by*cx)
        volumes.append(math.fsum(six_volume(i) for i in component)/6)
    multiplicities = Counter(len(uses) for uses in edges.values())
    boundary = multiplicities.get(1, 0)
    nonmanifold = sum(count for degree, count in multiplicities.items() if degree > 2)
    inconsistent = sum(len(uses) == 2 and sum(sign for _, sign in uses) != 0 for uses in edges.values())
    duplicates = sum(n - 1 for n in Counter(tuple(sorted(f)) for f in faces).values())
    return dict(vertex_count=len(points), facet_count=len(faces), edge_count=len(edges),
                edge_adjacency={str(k): v for k, v in sorted(multiplicities.items())},
                boundary_edges=boundary, nonmanifold_edges=nonmanifold,
                nonmanifold_vertices=nonmanifold_vertices, inconsistent_edges=inconsistent,
                degenerate_faces=degenerate, duplicate_faces=duplicates,
                closed=boundary == 0 and nonmanifold == 0,
                manifold=nonmanifold == 0 and nonmanifold_vertices == 0,
                consistently_oriented=inconsistent == 0, shell_count=len(components),
                signed_component_volumes=volumes, signed_volume=math.fsum(volumes),
                volume_method='centered-float64-fsum', bounds_min=lower, bounds_max=upper)


def weld_exact_mesh_vertices(points, faces):
    """Remap each face through the vertex map, without moving any vertex."""
    vertices, lookup, inverse = [], {}, []
    for point in points:
        key = tuple(float(v) for v in point)
        if key not in lookup:
            lookup[key] = len(vertices)
            vertices.append(key)
        inverse.append(lookup[key])
    # inverse has one item per old vertex, not per triangle corner.
    return vertices, [tuple(inverse[i] for i in face) for face in faces]


def _ascii_alias(directory: Path, *, force: bool = False) -> Path:
    """Preserve native relative DLL paths without non-ASCII command arguments."""
    import hashlib
    import tempfile
    directory = directory.resolve()
    if os.name != 'nt' or (not force and str(directory).isascii()):
        return directory
    alias_root = Path(os.environ.get('LOCALAPPDATA', tempfile.gettempdir())) / 'PartiCraft' / 'native-paths'
    alias_root.mkdir(parents=True, exist_ok=True)
    alias = alias_root / hashlib.sha256(str(directory).encode('utf-8')).hexdigest()[:20]
    if not alias.exists():
        created = subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', str(alias), str(directory)],
                                 capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        if created.returncode and not alias.exists():
            raise RuntimeError('无法准备原生软件的兼容启动路径。')
    if alias.resolve() != directory:
        raise RuntimeError('原生软件启动路径指向不正确，未启动进程。')
    return alias


def _native_argument(path: Path) -> str:
    runtime = runtime_root().resolve()
    resolved = path.resolve()
    try:
        relative = resolved.relative_to(runtime)
        return str(_ascii_alias(runtime) / relative)
    except ValueError:
        return str(_ascii_alias(path.parent) / path.name)


def environment(root: Path) -> dict:
    return dict(ok=True, summary='已读取原生几何环境。', default_provider='native',
                providers=providers(), workspace=str(root.resolve()),
                source_directory=str(root / 'scripts'), model_directory=str(root / 'models'),
                skills=[],
                native_helpers=dict(inspect_geometry='inspect_geometry(document=None, objects=None)：读取真实对象的精确几何信息。',
                                    native_task_phase='native_task_phase(code, **progress)：发布当前任务阶段。'),
                execution='内置精确几何建模环境（OCP / particraft_cad.sdk）。',
                publication='Scene.publish() 发布真实建模进度。')


def shared_runtime_path(spec: dict, root: Path | None = None) -> Path:
    identity = {key: spec.get(key) for key in ('command', 'bridge', 'args', 'env', 'version')}
    if root is not None:
        identity['project'] = os.path.normcase(str(root.resolve()))
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:16]
    return native_data_root() / ('native-' + digest)


def native_settings() -> dict:
    """Read product execution settings without inheriting model credentials."""
    value = read_json(native_data_root() / 'settings.json')
    return value if isinstance(value, dict) else {}


def native_memory_policy(settings=None) -> dict:
    # The same pure policy is shipped with the GUI bridge and the headless worker.
    # Loading its file avoids importing a GUI runtime into the MCP interpreter.
    location = runtime_root() / 'studio' / 'particraft_native' / 'memory_policy.py'
    if not location.is_file():
        for ancestor in Path(__file__).resolve().parents:
            for rel in (
                'apps/studio/runtime/particraft_native/memory_policy.py',
                '.local/runtime/studio/particraft_native/memory_policy.py',
            ):
                candidate = ancestor / rel
                if candidate.is_file():
                    location = candidate
                    break
            if location.is_file():
                break
    spec = importlib.util.spec_from_file_location('_particraft_native_memory_policy', location)
    if spec is None or spec.loader is None:
        raise RuntimeError('原生内存策略模块未准备完成，请同步受管运行环境。')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    actual = module.memory_status()
    settings = native_settings() if settings is None else settings
    return module.execution_policy(actual['total_bytes'], actual['available_bytes'], settings=settings)


@contextmanager
def native_pool_lock():
    """Serialize pool admission as well as launches across all MCP clients."""
    directory = native_data_root()
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / 'pool.lock').open('a+b') as lock:
        if os.name == 'nt':
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == 'nt':
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock, fcntl.LOCK_UN)


def _same_desktop(state: dict) -> bool:
    owner = os.environ.get('PARTICRAFT_DESKTOP_OWNER')
    recorded = (state.get('desktop_owner') or {}).get('instance')
    return recorded == owner if owner else not recorded


def _pool_entries(spec: dict) -> list[dict]:
    directory = native_data_root()
    entries = []
    for receipt in directory.glob('native-*/engine.json'):
        state = read_json(receipt)
        if (_managed_runtime_matches(state, spec)
                and engine_process_alive(state, spec)):
            metadata = read_json(receipt.parent / 'pool-state.json')
            if metadata.get('runtime_id') != state.get('runtime_id') or metadata.get('pid') != state.get('pid'):
                metadata = {}
            entries.append(dict(state=state, metadata=metadata))
    return entries


def _pool_touch(state: dict, policy: dict, active=None):
    if not state.get('runtime_base'):
        return
    base = Path(state['runtime_base'])
    value = read_json(base / 'pool-state.json')
    if value.get('runtime_id') != state.get('runtime_id') or value.get('pid') != state.get('pid'):
        value = dict(active=False, inactive_since=time.time())
    value.update(runtime_id=state.get('runtime_id'), pid=state.get('pid'),
                 gui_idle_seconds=policy['gui_idle_seconds'])
    if active is not False or 'last_used_at' not in value:
        value['last_used_at'] = time.time()
    if active is not None:
        if not active and value.get('active'):
            value['inactive_since'] = time.time()
        value['active'] = bool(active)
        if active:
            value.pop('inactive_since', None)
    atomic_json(base / 'pool-state.json', value)


def _pool_busy(entry: dict) -> bool:
    state = entry['state']
    if state.get('status') != 'ready' or state.get('busy') or state.get('export_busy'):
        return True
    runtime = Path(state['runtime_base'])
    worker = read_json(runtime.parent / 'cad-worker' / 'state.json')
    if (worker.get('task_id') and worker.get('owner_pid') == state.get('pid')
            and worker.get('owner_created_token') == (state.get('process_identity') or {}).get('created_token')):
        identity = process_identity(worker.get('pid'))
        if identity and identity.get('created_token') == worker.get('created_token'):
            # Closing the GUI's last KILL_ON_JOB_CLOSE handle would also stop a
            # worker currently executing for a different project's GUI client.
            return True
    directories = read_json(runtime / 'projects.json', {'items': []}).get('items', [])
    for directory in directories:
        base = provider_paths(Path(directory), state['provider'])
        if read_json(base / 'result-export-state.json').get('status') in ('running', 'starting', 'pending'):
            return True
        for receipt in (base / 'tasks').glob('cad-*.json'):
            if read_json(receipt).get('status') in ('queued', 'running'):
                return True
    return False


def _retire_pool_entry(entry: dict) -> bool:
    """A save acknowledgement and a normal exit are both required for reuse."""
    state = entry['state']
    if not _same_desktop(state) or _pool_busy(entry):
        return False
    directory = state.get('active_directory') or state.get('runtime_directory')
    if not isinstance(directory, str) or not directory:
        return False
    from .native_lifecycle import shutdown_engine
    outcome = shutdown_engine(Path(directory), dict(save=True, grace_seconds=3, expected_engine=state))
    return bool(outcome.get('stopped') and outcome.get('save_completed'))


def _admit_gui_runtime(spec: dict, target: Path, policy: dict):
    entries = _pool_entries(spec)
    target = target.resolve()
    now = time.time()
    # Sweep inactive expired sessions first; never retire the requested runtime.
    for entry in list(entries):
        metadata, state = entry['metadata'], entry['state']
        inactive = metadata.get('inactive_since')
        if (Path(state['runtime_base']).resolve() != target and not metadata.get('active')
                and isinstance(inactive, (int, float))
                and now - inactive >= policy['gui_idle_seconds'] and _retire_pool_entry(entry)):
            entries.remove(entry)
    if any(Path(item['state']['runtime_base']).resolve() == target for item in entries):
        return
    limit = policy['gui_max_processes']
    candidates = sorted((item for item in entries if not item['metadata'].get('active')),
                        key=lambda item: item['metadata'].get('last_used_at', item['state'].get('started_at', 0)))
    for entry in candidates:
        if len(entries) < limit:
            break
        if _retire_pool_entry(entry):
            entries.remove(entry)
    if len(entries) >= limit:
        raise NativeCapacityUnavailable('原生视图进程已达到当前内存档位上限；现有视图正在使用、执行、导出或尚未确认保存，请稍后再打开模型。')


def _engine_owns_project(state: dict, root: Path) -> bool:
    if state.get('runtime_scope') in (None, ''):
        return True
    try:
        if state.get('runtime_scope') == 'project':
            return Path(state['runtime_directory']).resolve() == root.resolve()
        if state.get('runtime_scope') == 'shared':
            base = Path(state['runtime_base'])
            physical = read_json(base / 'engine.json')
            registered = read_json(base / 'projects.json', {'items': []}).get('items', [])
            return (str(root.resolve()) in registered and physical.get('runtime_id') == state.get('runtime_id')
                    and physical.get('pid') == state.get('pid')
                    and physical.get('process_identity') == state.get('process_identity'))
        return False
    except (OSError, ValueError, TypeError, KeyError):
        return False


def _managed_runtime_matches(state: dict, spec: dict) -> bool:
    try:
        if state.get('runtime_scope') == 'project':
            directory = state.get('runtime_directory')
            if not isinstance(directory, str) or not Path(directory).is_absolute():
                return False
            expected = shared_runtime_path(spec, Path(directory))
        elif state.get('runtime_scope') in (None, 'shared'):
            expected = shared_runtime_path(spec)
        else:
            return False
        return Path(state['runtime_base']).resolve() == expected.resolve()
    except (OSError, ValueError, TypeError, KeyError):
        return False


def start_engine(root: Path, provider: str = 'native') -> dict:
    with native_pool_lock():
        return _start_engine_locked(root, provider)


def _start_engine_locked(root: Path, provider: str = 'native') -> dict:
    root = root.resolve()
    registry = providers()
    if provider not in registry:
        raise ValueError(f'未配置几何工具 {provider}；当前使用内置精确几何内核。')
    spec = registry[provider]
    if not spec['available']:
        raise ValueError(f'{spec.get("label", provider)} 运行环境不可用。')
    base = provider_paths(root, provider)
    base.mkdir(parents=True, exist_ok=True)
    legacy = read_json(base / 'engine.json')
    if (legacy.get('provider') == provider and _engine_owns_project(legacy, root)
            and engine_process_alive(legacy, spec) and _same_desktop(legacy)):
        return legacy
    launch_base = base
    launch_base.mkdir(parents=True, exist_ok=True)
    with (launch_base / 'launch.lock').open('a+b') as lock:
        if os.name == 'nt':
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        state = read_json(launch_base / 'engine.json')
        if state.get('provider') == provider and engine_process_alive(state, spec):
            if not _same_desktop(state):
                raise ValueError('该原生视图属于另一个桌面实例，未接管其窗口或模型。')
            return state
        atomic_json(base / 'host.json', dict(visible=False))
        atomic_json(base / 'host-ack.json', dict(visible=False, hosted=False))
        allowed = ('PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'USERPROFILE',
                   'APPDATA', 'LOCALAPPDATA', 'HOMEDRIVE', 'HOMEPATH', 'DISPLAY',
                   'SYSTEMDRIVE', 'COMSPEC', 'PATHEXT', 'PROGRAMDATA',
                   'PROGRAMFILES', 'PROGRAMFILES(X86)', 'COMMONPROGRAMFILES')
        env = {key: os.environ[key] for key in allowed if key in os.environ}
        env.update(PARTICRAFT_GEOMETRY_ROOT=str(root.resolve()),
                   PARTICRAFT_GEOMETRY_STATE=str(base),
                   PARTICRAFT_GEOMETRY_REQUIRE_HOST=os.environ.get('PARTICRAFT_GEOMETRY_REQUIRE_HOST', '0'),
                   PARTICRAFT_GEOMETRY_PROVIDER=provider, PYTHONUTF8='1',
                   PYTHONIOENCODING='utf-8')
        for key, value in spec.get('env', {}).items():
            env[key] = str(value)
        output = (launch_base / 'engine.log').open('ab')
        log_offset = output.tell()
        try:
            child = subprocess.Popen([spec['command'], *spec.get('args', []), spec['bridge']],
                                     cwd=root, env=env, stdout=output, stderr=output,
                                     stdin=subprocess.DEVNULL,
                                     creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        finally:
            output.close()
        state = dict(provider=provider, pid=child.pid, status='starting', started_at=time.time(),
                     log_path=str(launch_base / 'engine.log'), log_offset=log_offset)
        desktop_instance = os.environ.get('PARTICRAFT_DESKTOP_OWNER')
        desktop_pid = os.environ.get('PARTICRAFT_DESKTOP_PID')
        if (desktop_instance and re.fullmatch(r'[a-zA-Z0-9_-]{1,128}', desktop_instance)
                and desktop_pid and desktop_pid.isascii() and desktop_pid.isdecimal()
                and int(desktop_pid) > 0):
            state['desktop_owner'] = dict(instance=desktop_instance, pid=int(desktop_pid))
        identity = process_identity(child.pid)
        if identity:
            state['process_identity'] = identity
        atomic_json(base / 'engine.json', state)
        return state


def run_task(root: Path, args: dict) -> dict:
    accepted_at = time.time()
    root = root.resolve()
    # Validate the synchronous wait before writing a script or queuing work.
    # A bad polling argument must not report a failed call after executing it.
    try:
        wait = float(args.get('wait_seconds', 3))
    except (TypeError, ValueError) as exc:
        raise ValueError('等待时间应为有限数值；它只控制本次查询，不限制建模任务时长。') from exc
    if not math.isfinite(wait):
        raise ValueError('等待时间应为有限数值；它只控制本次查询，不限制建模任务时长。')
    wait = min(30.0, max(0.0, wait))
    operation = args.get('operation')
    if operation is not None:
        if not isinstance(operation, dict):
            raise ValueError('原生操作回执必须是对象。')
        operation = json.loads(json.dumps(operation, ensure_ascii=False))
    source = args.get('source')
    source_path = args.get('source_path')
    if bool(source) == bool(source_path):
        raise ValueError('请提供 source 或 source_path 中的一项。')
    if source_path:
        source_file = Path(source_path)
        if not source_file.is_absolute():
            source_file = root / source_file
        source_file = source_file.resolve()
        source_bytes = source_file.read_bytes()
        source = source_bytes.decode('utf-8-sig')
    else:
        task_label = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', str(args.get('title') or '原生建模')).strip(' .') or '原生建模'
        source_file = root / 'scripts' / (task_label[:100] + '-' + uuid4().hex[:8] + '.py')
        source_file.parent.mkdir(parents=True, exist_ok=True)
        source_bytes = str(source).encode('utf-8')
        source_file.write_bytes(source_bytes)
    # Syntax errors are reported before queuing; there is no AST capability gate.
    compile(source, str(source_file), 'exec')
    provider = str(args.get('provider') or 'native')
    engine = start_engine(root, provider)
    task_id = 'cad-' + uuid4().hex
    # Keep the accepted bytes independent of later edits/retries to source_path.
    # __file__ and traceback filenames remain the original project path in the
    # native bridge, so relative project resources retain their normal meaning.
    execution_source = provider_paths(root, provider) / 'sources' / (task_id + '.py')
    execution_source.parent.mkdir(parents=True, exist_ok=True)
    execution_source.write_bytes(source_bytes)
    task = dict(task_id=task_id, title=str(args.get('title') or source_file.stem),
                source_path=str(source_file), execution_source_path=str(execution_source),
                execution_source_sha256=hashlib.sha256(source_bytes).hexdigest(),
                provider=provider, status='queued',
                created_at=accepted_at, checkpoints=[])
    settings = native_settings()
    task['execution_settings'] = {key: settings[key] for key in ('native_execution_mode', 'memory_policy') if key in settings}
    if operation is not None:
        task['operation'] = operation
    atomic_json(provider_paths(root, provider) / 'tasks' / (task_id + '.json'), task)
    atomic_json(paths(root) / 'current.json', dict(task_id=task_id, provider=provider))
    if engine.get('runtime_id') and engine.get('runtime_base'):
        atomic_json(Path(engine['runtime_base']) / 'requests' / (task_id + '.json'),
                    dict(directory=str(root), task_id=task_id, created_at=task['created_at']))
    end = time.monotonic() + wait
    while time.monotonic() < end:
        task = _read_task_receipt(root, provider_paths(root, provider), task_id, engine) or task
        if task['status'] in ('completed', 'failed', 'cancelled'):
            break
        if not engine_process_alive(engine):
            task.update(status='failed', error='原生几何进程在启动或执行时退出。请查看 engine.log。')
            atomic_json(provider_paths(root, provider) / 'tasks' / (task_id + '.json'), task)
            break
        time.sleep(.15)
    return task_result(root, task_id)


def _read_task_receipt(root: Path, base: Path, task_id: str, engine: dict) -> dict:
    task = read_json(base / 'tasks' / (task_id + '.json'))
    runtime = engine.get('runtime_base')
    if not runtime:
        return task
    fallback_path = Path(runtime) / 'task-receipts' / (task_id + '.json')
    fallback = read_json(fallback_path)
    if not isinstance(fallback, dict):
        return task
    recovered = fallback.get('task')
    if not isinstance(recovered, dict):
        return task
    # The fallback exists only when the project receipt could not be written.
    # Never accept another conversation/provider's file, a stale terminal
    # receipt, or a queued/running snapshot as an execution outcome.
    try:
        same_directory = Path(fallback.get('directory', '')).resolve() == root.resolve()
    except (OSError, ValueError):
        same_directory = False
    if (not same_directory or fallback.get('provider') != engine.get('provider')
            or recovered.get('task_id') != task_id or not recovered.get('receipt_error')
            or recovered.get('status') not in ('completed', 'failed', 'cancelled')):
        return task
    if task.get('status') in ('completed', 'failed', 'cancelled'):
        recovered_at = recovered.get('completed_at')
        recorded_at = task.get('completed_at')
        if (not isinstance(recovered_at, (int, float)) or not math.isfinite(recovered_at)
                or not isinstance(recorded_at, (int, float)) or recovered_at <= recorded_at):
            return task
    return dict(recovered, recovered_receipt_path=str(fallback_path))


def engine_startup_state(engine: dict) -> dict:
    """Separate confirmed startup errors from a live model still restoring."""
    if engine.get('status') != 'starting': return engine
    started = engine.get('started_at')
    expired = isinstance(started, (int, float)) and time.time() - started >= 30
    text = ''
    log = engine.get('log_path')
    if log:
        try:
            with Path(log).open('rb') as stream:
                stream.seek(0, 2)
                size = stream.tell()
                stream.seek(max(int(engine.get('log_offset', 0)), size - 8192))
                text = stream.read(8192).decode('utf-8', errors='replace')
        except (OSError, ValueError, TypeError):
            pass
    reason = None
    if 'Could not find the Qt platform plugin' in text or 'no Qt platform plugin could be initialized' in text:
        reason = '原生引擎启动失败：找不到或无法加载 Qt 窗口插件。请检查原生运行环境后重试。'
    elif 'No modules found' in text and 'native-paths' in text:
        reason = '原生引擎启动失败：兼容启动路径未包含完整的原生模块目录。请检查运行环境后重试。'
    if reason:
        return dict(engine, status='error', error=reason, reason='native_startup_failed')
    if expired:
        return dict(engine, startup_wait_seconds=max(0, int(time.time() - started)),
                    startup_message='原生引擎仍在初始化或恢复已保存模型，排队任务会在就绪后执行。')
    return engine


def inline_watchdog(task: dict, engine: dict, settings=None, *, now=None) -> dict | None:
    """Report a stalled inline GUI without turning observation into a kill."""
    if task.get('status') != 'running' or (task.get('execution') or {}).get('mode') != 'inline':
        return None
    settings = native_settings() if settings is None else settings
    def threshold(key, default):
        value = settings.get(key, default)
        return float(value) if isinstance(value, (int, float)) and math.isfinite(value) and value > 0 else default
    now = time.time() if now is None else now
    started, heartbeat = task.get('started_at'), engine.get('heartbeat_at')
    if not all(isinstance(value, (int, float)) and math.isfinite(value) for value in (started, heartbeat)):
        return None
    if (now - started < threshold('inline_watchdog_seconds', 120)
            or now - heartbeat < threshold('heartbeat_stale_seconds', 15)):
        return None
    return dict(code='NATIVE_INLINE_UNRESPONSIVE', reason='native_inline_unresponsive',
                message='原生进程无响应；可终止原生视图进程后重新打开已保存模型。未保存的修改可能丢失，请先明确确认恢复操作。',
                message_key='native.execution.inline_unresponsive',
                recovery=dict(action='terminate_native_view', method='shutdown',
                    requires_confirmation=True, warning_key='native.execution.unsaved_changes_warning',
                    args=dict(save=False, force_after_timeout=True, expected_engine=engine)))


def wait_for_task(root: Path, task_id: str | None = None, wait_seconds=20) -> dict:
    """Bound an Agent status query, never the lifetime of the native operation.

    Desktop/SDK state reads remain immediate. During the wait, stat the two real
    receipt locations and read only changed receipts; full geometry/engineering
    projections are loaded at the boundaries. Pin the task so a later queued
    command cannot replace the result being awaited.
    """
    try:
        wait = float(wait_seconds)
    except (ValueError, TypeError) as error:
        raise ValueError('等待时间应为有限数值；它不限制建模任务时长。') from error
    if isinstance(wait_seconds, bool) or not math.isfinite(wait):
        raise ValueError('等待时间应为有限数值；它不限制建模任务时长。')
    wait = min(30., max(0., wait))
    result = task_result(root, task_id)
    task, engine = result.get('task') or {}, result.get('engine') or {}
    if not wait or task.get('status') not in ('queued', 'running') or engine.get('status') in (None, 'stopped', 'error'):
        return result
    task_id = task['task_id']
    base = provider_paths(root, task.get('provider') or engine.get('provider'))
    receipts = [base / 'tasks' / (task_id + '.json')]
    if engine.get('runtime_base'):
        receipts.append(Path(engine['runtime_base']) / 'task-receipts' / (task_id + '.json'))
    def stamp(path):
        try:
            stat = path.stat()
            return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns
        except OSError:
            return None
    previous = None
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if (base / 'cancel' / (task_id + '.json')).is_file() or not engine_process_alive(engine):
            break
        versions = tuple(stamp(path) for path in receipts)
        if versions != previous:
            latest = _read_task_receipt(root, base, task_id, engine)
            if latest.get('status') not in ('queued', 'running'):
                break
            previous = versions
        time.sleep(min(.2, max(0., end - time.monotonic())))
    return task_result(root, task_id)


def task_status_summary(task):
    status = task.get('status')
    if status == 'failed' and isinstance(task.get('error'), str) and task['error'].strip():
        return '原生建模失败。' + task['error'].strip().splitlines()[0][:400]
    if status != 'cancelled':
        return {'completed': '原生脚本已执行结束；回执包含现有模型与文件状态。',
                'failed': '原生建模失败，请查看具体诊断。'}.get(status, '已读取原生建模状态。')
    cancellation = task.get('cancellation') or {}
    if cancellation.get('model_committed') is True:
        return '本任务在模型提交后取消；已提交的成果保留，不会继续执行建模。'
    started = (task.get('execution') or {}).get('script_started_at')
    began = isinstance(started, (int, float)) and not isinstance(started, bool) and math.isfinite(started) and started > 0
    summary = '脚本已开始执行，随后被取消。' if began else '本任务已取消；脚本是否开始执行尚未确认。'
    progress = task.get('worker_progress') or {}
    phase = progress.get('label') or progress.get('code')
    if began and isinstance(phase, str) and phase:
        summary += f'取消前最后记录的阶段：{phase}。'
    if cancellation.get('phase') == 'before_commit' and cancellation.get('model_committed') is False:
        summary += '本轮未提交模型；原有已保存文件保留。'
        summary += '这里的取消点仅指模型提交边界，不证明建模或重算尚未进行；未确认的执行步骤保持未知。'
    else:
        summary += '已保存的成果保留；是否提交新模型以检查点和文件记录为准。'
    return summary


def task_result(root: Path, task_id: str | None = None) -> dict:
    current = read_json(paths(root) / 'current.json')
    base = provider_paths(root, current.get('provider'))
    task_id = task_id or current.get('task_id')
    if task_id and not re.fullmatch(r'cad-[0-9a-f]{32}', task_id):
        raise ValueError('几何任务引用无效。')
    if task_id and not (base / 'tasks' / (task_id + '.json')).is_file():
        matches = list((paths(root) / 'providers').glob('*/tasks/' + task_id + '.json'))
        if len(matches) != 1:
            raise ValueError('找不到该几何任务；请检查项目和任务引用。')
        base = matches[0].parent.parent
    engine = read_json(base / 'engine.json')
    if engine.get('runtime_id') and engine.get('runtime_base') and _engine_owns_project(engine, root):
        physical = read_json(Path(engine['runtime_base']) / 'engine.json')
        if (physical.get('runtime_id') == engine['runtime_id']
                and physical.get('provider') == engine.get('provider')
                and _engine_owns_project(physical, root)):
            engine = physical
    if engine and (not _engine_owns_project(engine, root) or not engine_process_alive(engine)):
        engine = dict(engine, status='stopped')
        exit_path = _engine_exit_path(engine)
        observation = read_json(exit_path) if exit_path else {}
        if (observation and observation.get('pid') == engine.get('pid')
                and observation.get('runtime_id') == engine.get('runtime_id')
                and observation.get('process_identity') == engine.get('process_identity')
                and observation.get('provider') == engine.get('provider')):
            engine['exit_observation'] = dict(observation, receipt_path=str(exit_path))
    engine = engine_startup_state(engine)
    task = _read_task_receipt(root, base, task_id, engine) if task_id else {}
    if task and task.get('status') in ('running', 'queued') and engine.get('status') in ('stopped', 'error'):
        task.update(status='failed', error=engine.get('error') or '原生几何进程已停止；原生模型文件与脚本仍保留。')
        atomic_json(base / 'tasks' / (task_id + '.json'), task)
    if task and task.get('status') in ('queued', 'running'):
        if read_json(base / 'cancel' / (task_id + '.json')).get('cancel') is True:
            task = dict(task, cancel_requested=True)
        progress = read_json(base / 'progress' / (task_id + '.json'))
        if (isinstance(progress, dict) and isinstance(progress.get('directory'), str)
                and isinstance(engine.get('active_directory', str(root)), str)
                and progress.get('task_id') == task_id and progress.get('pid') == engine.get('pid')
                and progress.get('runtime_id') == engine.get('runtime_id')
                and engine.get('status') != 'stopped'
                and _engine_owns_project(engine, root)
                and Path(engine.get('active_directory') or str(root)).resolve() == root.resolve()
                and Path(progress.get('directory') or '').resolve() == root.resolve()):
            task = dict(task, progress=progress)
    stalled = inline_watchdog(task, engine) if task else None
    if stalled:
        task = dict(task, diagnostic=stalled)
    document = read_json(base / 'document.json') or None
    from . import engineering
    try:
        engineering_state = engineering.reconcile(root, document=document)
    except (OSError, ValueError, RuntimeError) as error:
        engineering_state = dict(ok=False, summary='工程来源记录暂不可读取。', error=str(error))
    workspace = read_json(base / 'workspace-state.json') or None
    result_view = read_json(base / 'result-state.json') or None
    def belongs(value):
        return bool(value and engine and engine.get('status') != 'stopped'
                    and value.get('runtime_id') == engine.get('runtime_id')
                    and value.get('pid') == engine.get('pid')
                    and Path(value.get('directory') or '').resolve() == root.resolve()
                    and Path(engine.get('active_directory') or str(root)).resolve() == root.resolve())
    request = read_json(base / 'result-request.json')
    display_request = None
    if request.get('directory') == str(root.resolve()) and request.get('request_id'):
        from . import native_results
        display_request = native_results.display_status(root, request['request_id'])
    return dict(ok=engine.get('status') not in ('stopped', 'error') and task.get('status') not in ('failed', 'cancelled'),
                summary=stalled['message'] if stalled else engine.get('error') if engine.get('status') == 'error' else engine.get('startup_message') if engine.get('status') == 'starting' and engine.get('startup_message') else task_status_summary(task),
                task=task or None, engine=engine or None,
                document=document, engineering=engineering_state,
                workspace=workspace if belongs(workspace) else None,
                result_view=result_view if belongs(result_view) else None,
                display_request=display_request,
                selected_references=read_json(base / 'selected-references.json', {'items': []}).get('items', []),
                references=read_json(base / 'references.json', {'items': []}).get('items', []))


def agent_result(result: dict, detail: str = 'summary', *, directory: Path | None = None) -> dict:
    """Project native receipts to bounded metadata for ordinary MCP status reads.

    SDK/desktop callers still receive ``task_result`` verbatim. Only the Agent
    adapter calls this projection. Full current geometry and checkpoints remain
    available through ``read_model_receipt`` or ``get_geometry_task(detail='full')``; authoritative task
    files and SDK results are never rewritten by this projection.
    """
    if detail not in ('summary', 'full'):
        raise ValueError('几何回执 detail 应为 summary 或 full。')
    if detail == 'full':
        return result
    from .native_geometry_summary import compact_measurements, published_measurements
    projected = dict(result)
    for key in ('references', 'selected_references'):
        values = result.get(key)
        if isinstance(values, list) and len(values) > 16:
            projected[key] = values[-16:]
            projected[key + '_count'] = len(values)
            projected[key + '_omitted'] = len(values) - 16
    if isinstance(result.get('engineering'), dict):
        tree = result['engineering']
        projected['engineering'] = {key: tree[key] for key in ('schema', 'revision', 'title', 'summary', 'freshness', 'error') if key in tree}
        if directory is not None:
            projected['engineering']['path'] = str(Path(directory) / '.particraft/engineering/tree.json')
        projected['engineering']['node_count'] = len(tree.get('nodes', []))
    task = result.get('task')
    document_state = result.get('document')
    if isinstance(document_state, dict):
        # Counts and document identities use already published facts. Avoid
        # repeating every feature and then copying it again into visible_shapes.
        documents = []
        visible_count = 0
        feature_count = 0
        inspection_pending = document_state.get('publication_state') == 'synchronizing'
        paths_to_documents = {}
        for document in document_state.get('documents') or []:
            if not isinstance(document, dict):
                continue
            features = document.get('features') or []
            pending = document.get('inspection_pending') is True
            inspection_pending = inspection_pending or pending
            metadata = {key: value for key, value in document.items() if key != 'features'}
            metadata.update(feature_count=None if pending else len(features), feature_details_omitted=True)
            documents.append(metadata)
            feature_count += len(features)
            identity = dict(document=document.get('name'), document_label=document.get('label'),
                            path=document.get('path'), file_sha256_at_publication=document.get('sha256'))
            if document.get('path'):
                try:
                    canonical = os.path.normcase(str(Path(document['path']).resolve()))
                except (OSError, ValueError):
                    canonical = document['path']
                paths_to_documents.setdefault(canonical, []).append(identity)
            for feature in features:
                if (not isinstance(feature, dict) or not feature.get('visible')
                        or feature.get('physical_geometry') is False
                        or not any(feature.get(key) for key in ('faces', 'edges', 'solids', 'dimensions'))):
                    continue
                visible_count += 1
        compact_document = {key: value for key, value in document_state.items() if key != 'documents'}
        compact_document.update(documents=documents, document_count=len(documents), feature_count=None if inspection_pending else feature_count,
                                feature_details_omitted=True)
        if len(documents) > 16:
            active_name = document_state.get('active_document')
            active = next((item for item in documents if item.get('name') == active_name), None)
            leading = [item for item in documents[:16] if item is not active]
            compact_document['documents'] = ([active] + leading[:15]) if active is not None else leading
            compact_document['documents_omitted'] = len(documents) - 16
        projected['document'] = compact_document
        projected['geometry_measurements'] = published_measurements(document_state)
        checkpoints = task.get('checkpoints') if isinstance(task, dict) else None
        last = next((item for item in reversed(checkpoints or []) if isinstance(item, dict)), {})
        checkpoint_revision = last.get('revision')
        revision = document_state.get('revision')
        relation = 'unknown'
        if checkpoint_revision is not None and revision is not None:
            relation = 'same_revision' if checkpoint_revision == revision else 'different_revision'
        elif isinstance(task, dict) and task.get('status') in ('queued', 'running'):
            relation = 'task_not_yet_published'
        if inspection_pending:
            relation = 'publication_pending'
        projected['delivery_state'] = dict(
            current_revision=revision, current_published_at=document_state.get('updated_at'),
            queried_task_id=task.get('task_id') if isinstance(task, dict) else None,
            task_checkpoint_revision=checkpoint_revision, current_vs_task_checkpoint=relation,
            visible_shape_count=None if inspection_pending else visible_count, document_count=len(documents),
            feature_count=None if inspection_pending else feature_count,
            inspection_pending=inspection_pending,
            object_details_available='get_geometry_task(detail="full")',
            shared_file_conflicts=[dict(path=key, documents=items) for key, items in paths_to_documents.items()
                                   if len(items) > 1],
            requirement_validation='not_inferred_from_script_status',
            note=('模型文件已更新，视图与对象测量仍在同步；数量未知，不是空模型，旧 revision 的数量不能代表新文件。'
                  if inspection_pending else
                  'document 是最近发布状态的文件与数量摘要；对象详情和历史检查点可用 detail=full 读取。文件哈希对应发布时的整个原生文件。'),
        )
    if not isinstance(task, dict):
        return projected
    compact_task = dict(task)
    projected['task'] = compact_task
    operation_result = task.get('operation_result')
    if isinstance(operation_result, dict) and operation_result.get('kind') == 'import':
        compact_operation = dict(operation_result)
        measurements = operation_result.get('geometry_measurements')
        if isinstance(measurements, dict):
            compact_operation['geometry_measurements'] = compact_measurements(measurements)
        for field in ('created_objects', 'updated_objects'):
            objects = compact_operation.pop(field, None)
            if isinstance(objects, list):
                compact_operation[field.replace('_objects', '_count')] = len(objects)
                compact_operation[field + '_omitted'] = True
        compact_task['operation_result'] = compact_operation
    task_id = task.get('task_id')
    receipt = None
    if directory is not None and isinstance(task_id, str) and re.fullmatch(r'cad-[0-9a-f]{32}', task_id):
        root = Path(directory).resolve()
        # A shared engine may currently serve another project/provider. The
        # requested task's provider and real receipt, not that engine, identify
        # the historical result. Legacy receipts may lack the provider field.
        candidate = provider_paths(root, task.get('provider')) / 'tasks' / (task_id + '.json')
        if candidate.is_file():
            receipt = candidate
        else:
            matches = list((paths(root) / 'providers').glob('*/tasks/' + task_id + '.json'))
            if len(matches) == 1:
                receipt = matches[0]
        if receipt is not None:
            compact_task['full_task_path'] = str(receipt)
            # Full execution telemetry is on disk; keep decision data in the
            # current tool reply before the Agent applies its context budget.
            for key in ('progress', 'timings'):
                values = compact_task.get(key)
                if isinstance(values, dict) and ('geometry_getters' in values or 'execution' in values):
                    compact_task[key] = {name: value for name, value in values.items()
                                         if name not in ('geometry_getters', 'execution')}
            worker = compact_task.get('worker')
            if isinstance(worker, dict):
                redundant = {'unchanged_objects', 'object_visibility', 'recreated_objects', 'recreated_documents'}
                if isinstance(compact_task.get('model_publication'), dict):
                    redundant.update(('files', 'deleted_document_paths'))
                redundant.update(key for key in ('stdout', 'traceback', 'native_errors', 'log_path', 'diagnostic',
                                                 'view_intents', 'view_replay', 'external_writes')
                                 if key in compact_task and compact_task[key] == worker.get(key))
                compact_task['worker'] = {key: value for key, value in worker.items() if key not in redundant}
        recovered_path = task.get('recovered_receipt_path')
        if isinstance(recovered_path, str):
            recovered = read_json(Path(recovered_path))
            wrapper_task = recovered.get('task') if isinstance(recovered, dict) else None
            if (isinstance(wrapper_task, dict) and wrapper_task.get('task_id') == task_id
                    and recovered.get('directory') == str(root)
                    and recovered.get('provider') == task.get('provider')
                    and wrapper_task.get('status') == task.get('status')):
                if receipt is not None:
                    compact_task['project_task_path'] = str(receipt)
                receipt = Path(recovered_path)
                compact_task['full_task_path'] = str(receipt)
                compact_task['full_task_json_pointer'] = '/task'
    checkpoints = task.get('checkpoints')
    if isinstance(checkpoints, list):
        compact_task['checkpoint_count'] = len(checkpoints)
        compact_checkpoints = []
        omitted = False
        checkpoint_preview = checkpoints if len(checkpoints) <= 24 else checkpoints[:1] + checkpoints[-23:]
        if len(checkpoint_preview) < len(checkpoints):
            compact_task['checkpoints_omitted'] = len(checkpoints) - len(checkpoint_preview)
        for checkpoint in checkpoint_preview:
            if not isinstance(checkpoint, dict):
                compact_checkpoints.append(checkpoint)
                continue
            metadata = dict(checkpoint)
            if 'documents' in metadata:
                documents = metadata.pop('documents')
                metadata['document_snapshots_omitted'] = True
                if isinstance(documents, list):
                    metadata['document_count'] = len(documents)
                    metadata['feature_count'] = sum(
                        len(document.get('features') or []) for document in documents
                        if isinstance(document, dict))
                omitted = True
            compact_checkpoints.append(metadata)
        compact_task['checkpoints'] = compact_checkpoints
        if omitted:
            compact_task['checkpoint_documents_omitted'] = True
    stdout = task.get('stdout')
    if isinstance(stdout, str):
        encoded = stdout.encode('utf-8')
        if len(encoded) > 4096:
            tail = encoded[-4096:].decode('utf-8', errors='ignore')
            compact_task.update(stdout=tail, stdout_truncated=True,
                                stdout_total_bytes=len(encoded),
                                stdout_retained_bytes=len(tail.encode('utf-8')))
            # New engines keep the complete stream in a per-task log. Earlier
            # receipts still retain their original captured stdout in task JSON.
            log_path = task.get('log_path') or (str(receipt) if receipt else None)
            if log_path:
                compact_task['stdout_log_path'] = log_path
    return projected


def attach_task_snapshots(root: Path, result: dict) -> dict:
    """Expose recorded native PNGs to the user without sending them to the model."""
    task = result.get('task') or {}
    if task.get('status') != 'completed' or not task.get('geometry_snapshots'):
        return result
    from .image_delivery import image_content
    directory = (provider_paths(root, task.get('provider')) / 'captures').resolve()
    root = root.resolve()
    if not directory.is_relative_to(root):
        return result
    images = []
    for snapshot in task['geometry_snapshots']:
        if not isinstance(snapshot, dict) or snapshot.get('status') != 'saved' or not snapshot.get('path'):
            continue
        try:
            image = Path(snapshot['path']).resolve()
            if not image.is_relative_to(directory) or image.suffix.lower() != '.png':
                continue
            with image.open('rb') as stream:
                data = stream.read(5 * 1024 * 1024 + 1)
        except (OSError, ValueError):
            continue
        if len(data) > 5 * 1024 * 1024 or not data.startswith(b'\x89PNG\r\n\x1a\n'):
            continue
        block = image_content(data, image, 'deliverable')
        block['annotations']['audience'] = ['user']
        images.append(block)
    if not images:
        return result
    return dict(result, _user_images=images, image_presentation='deliverable')


def cancel_task(root: Path, task_id: str | None = None) -> dict:
    task_id = task_id or read_json(paths(root) / 'current.json').get('task_id')
    if not task_id or not re.fullmatch(r'cad-[0-9a-f]{32}', task_id):
        raise ValueError('没有可取消的几何任务。')
    matches = list((paths(root) / 'providers').glob('*/tasks/' + task_id + '.json'))
    if len(matches) != 1:
        raise ValueError('找不到该几何任务；请检查项目和任务引用。')
    atomic_json(matches[0].parent.parent / 'cancel' / (task_id + '.json'), dict(cancel=True))
    task = read_json(matches[0])
    publication = task.get('model_publication')
    return dict(ok=True, summary='已请求中断原生建模；已保存的模型仍保留。', task_id=task_id,
                cancel_requested=True, task_status=task.get('status'),
                model_publication=publication if isinstance(publication, dict) else None)


def host(root: Path, payload: dict) -> dict:
    # Host messages are supplied by the authenticated desktop, never model code.
    base = provider_paths(root)
    atomic_json(base / 'host.json', payload)
    engine = read_json(base / 'engine.json')
    if engine.get('runtime_id') and engine.get('runtime_base'):
        shared = Path(engine['runtime_base'])
        physical = read_json(shared / 'engine.json')
        current = read_json(shared / 'control.json')
        if (physical.get('runtime_id') == engine['runtime_id']
                and physical.get('pid') == engine.get('pid')
                and physical.get('process_identity') == engine.get('process_identity')
                and _engine_owns_project(engine, root) and _same_desktop(engine)
                and (payload.get('visible') or payload.get('quit') or payload.get('reload')
                     or current.get('directory') == str(root.resolve()))):
            atomic_json(shared / 'control.json', dict(payload, directory=str(root.resolve())))
            with native_pool_lock():
                policy = native_memory_policy()
                if payload.get('visible'):
                    spec = providers().get(engine.get('provider'))
                    for entry in _pool_entries(spec) if spec else []:
                        other = entry['state']
                        if other.get('runtime_id') != engine['runtime_id'] and _same_desktop(other):
                            _pool_touch(other, policy, active=False)
                _pool_touch(physical, policy, active=bool(payload.get('visible')))
    return dict(ok=True)


def set_workspace_mode(root: Path, mode: str, wait_seconds=12) -> dict:
    """Use the same queued, authoritative mode command as the desktop header."""
    if mode not in ('pre', 'post'):
        raise ValueError('请选择前处理或后处理阶段。')
    root = root.resolve()
    state = task_result(root)
    engine = state.get('engine') or {}
    if engine.get('status') != 'ready' or not engine_process_alive(engine):
        raise ValueError('当前原生视口尚未就绪，请先恢复当前模型。')
    if Path(engine.get('active_directory') or str(root)).resolve() != root:
        raise ValueError('原生视口已切换到其他对话，请先恢复当前模型。')
    base = provider_paths(root, 'native')
    request_id = uuid4().hex
    atomic_json(base / 'engineering-navigation.json', dict(request_id=request_id, directory=str(root),
        runtime_id=engine.get('runtime_id'), pid=engine.get('pid'), created_at=time.time()))
    atomic_json(base / 'commands' / (request_id + '.json'), dict(action='workspace_mode', mode=mode, request_id=request_id))
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        actual = task_result(root)
        if ((actual.get('engine') or {}).get('runtime_id') != engine.get('runtime_id')
                or (actual.get('engine') or {}).get('pid') != engine.get('pid')
                or Path((actual.get('engine') or {}).get('active_directory') or str(root)).resolve() != root):
            raise ValueError('原生视口或对话已切换，较早的阶段切换已停止。')
        navigation = read_json(base / 'engineering-navigation.json')
        if navigation.get('request_id') != request_id:
            return dict(ok=True, status='superseded', summary='较新的查看操作已替代本次请求；不重复执行旧切换。')
        receipt = read_json(base / 'command-results' / (request_id + '.json'))
        if receipt.get('request_id') == request_id:
            if receipt.get('ok') is False:
                return dict(ok=False, summary=receipt.get('error') or '工作区未能切换。', workspace=actual.get('workspace'))
            workspace = actual.get('workspace') or {}
            if workspace.get('mode') == mode and not workspace.get('pending'):
                return dict(ok=True, summary='已切换到前处理。' if mode == 'pre' else '已切换到后处理。', workspace=workspace)
        time.sleep(.1)
    return dict(ok=True, pending=True, summary='切换已排队，当前画面尚未确认；请查询现有原生状态，不重复切换。', request_id=request_id)


def capture_view(root: Path, presentation='diagnostic', filename=None) -> dict:
    from . import image_delivery
    presentation = image_delivery.presentation(presentation)
    current = task_result(root)
    task = current.get('task') or {}
    engine = current.get('engine') or {}
    if engine.get('status') in ('stopped', 'error'):
        message = engine.get('error') or '原生几何进程已停止，已保存的模型和脚本仍保留；请先恢复原生视图，无需重新建模。'
        return agent_result(dict(ok=False, summary=message, error=message,
                                 reason=engine.get('reason') or 'native_engine_stopped', task=task or None, engine=engine),
                            directory=root)
    if task.get('status') in ('queued', 'running'):
        activity = '正在排队' if task['status'] == 'queued' else '仍在执行'
        message = f'当前原生建模任务{activity}；请读取任务进度，完成后再截取视图，无需重新建模或调整视角。'
        return agent_result(dict(ok=False, summary=message, error=message,
                                 reason='native_task_busy', task=task), directory=root)
    base = provider_paths(root)
    expected = {key: engine.get(key) for key in ('pid', 'runtime_id', 'active_directory')}
    request_id = uuid4().hex
    receipt = base / 'captures' / (request_id + '.json')
    atomic_json(base / 'commands' / (request_id + '.json'), dict(action='capture', request_id=request_id))
    deadline = time.monotonic() + 8
    refusal, retried_host = None, None
    while time.monotonic() < deadline:
        actual_engine = read_json(base / 'engine.json') if engine else {}
        if actual_engine.get('runtime_base'):
            actual_engine = read_json(Path(actual_engine['runtime_base']) / 'engine.json')
        if engine and any(actual_engine.get(key) != value for key, value in expected.items()):
            raise NativeCaptureError('截图期间原生运行环境或对话已切换，请读取当前视图状态。',
                                     reason='superseded', receipt_path=receipt)
        result = read_json(receipt)
        if result:
            if result.get('error'):
                host = read_json(base / 'host.json')
                if result.get('reason') in ('pane_collapsed', 'viewport_unavailable') and host.get('parent'):
                    # Completed CAD work can precede the renderer's reattach.
                    # Wait inside this call's existing deadline, never show a
                    # hidden pane or ask the model to rebuild/retake repeatedly.
                    refusal = (result, receipt)
                    ack = read_json(base / 'host-ack.json')
                    host_id = host.get('request_id')
                    if (host.get('visible') and ack.get('visible') and ack.get('hosted')
                            and host_id and ack.get('request_id') == host_id
                            and ack.get('parent') == host.get('parent') and retried_host != host_id
                            and (not engine.get('runtime_id') or (ack.get('runtime_id') == engine['runtime_id']
                                 and Path(ack.get('active_directory') or '').resolve() == root.resolve()))):
                        retried_host = host_id
                        request_id = uuid4().hex
                        receipt = base / 'captures' / (request_id + '.json')
                        atomic_json(base / 'commands' / (request_id + '.json'), dict(action='capture', request_id=request_id))
                    else:
                        time.sleep(.1)
                    continue
                raise NativeCaptureError(result['error'], reason=result.get('reason'), receipt_path=receipt)
            data = Path(result['path']).read_bytes()
            context_document = agent_result(dict(document=read_json(base / 'document.json')), directory=root).get('document')
            if (context_document and context_document.get('revision') is not None
                    and context_document['revision'] != result.get('revision')):
                raise NativeCaptureError('截图与当前模型发布版本不一致，请查询当前视图后重试。',
                                         reason='superseded', receipt_path=receipt)
            context = dict(provider=engine.get('provider') or 'native', width=result['width'], height=result['height'],
                           revision=result['revision'], document=context_document)
            if (result.get('framing') or {}).get('camera_isolation') == 'detached_native_camera':
                context['capture_framing'] = dict(method='native_scene_fit',
                    interactive_camera_unchanged=True, view_direction='copied_from_interactive_camera')
            if result.get('result'):
                context['result'] = result['result']
            else:
                from .studio_result_tools import discretization_preview_status
                nat_rev = result.get('revision')
                context['discretization_preview'] = discretization_preview_status(
                    root,
                    native_revision=nat_rev if isinstance(nat_rev, int) and not isinstance(nat_rev, bool) else None,
                )
            return dict(ok=True, summary='已截取当前原生视图；图像回执不证明目标对象已呈现。',
                        request_id=request_id, receipt_path=str(receipt),
                        viewport_identity=expected, presentation_verified=False, vision_context=context,
                        **image_delivery.capture_result(root, data, purpose=presentation,
                            source=Path(result['path']), filename=filename, result_view=bool(result.get('result'))))
        time.sleep(.1)
    if refusal is not None:
        result, receipt = refusal
        raise NativeCaptureError(result['error'], reason=result.get('reason'), receipt_path=receipt)
    raise ValueError('原生视图仍在建模或尚未准备好，当前无法截图。')


def main():
    request = json.loads(sys.stdin.buffer.read().decode('utf-8-sig'))
    root = Path(request['directory']).resolve()
    method = request['method']
    args = request.get('args') or {}
    try:
        if method == 'environment': result = environment(root)
        elif method == 'state': result = task_result(root, args.get('task_id'))
        elif method == 'start': result = start_engine(root, args.get('provider', 'native'))
        elif method == 'run': result = run_task(root, args)
        elif method == 'cancel': result = cancel_task(root, args.get('task_id'))
        elif method == 'cancel_run':
            from .project_task_control import cancel
            result = cancel(root, args)
        elif method == 'resource_status':
            from .project_resources import snapshot
            result = snapshot(root)
        elif method == 'shutdown':
            from .native_lifecycle import shutdown_engine
            result = shutdown_engine(root, args)
        elif method == 'host': result = host(root, args)
        elif method == 'engineering_action':
            from .engineering_actions import invoke
            result = invoke(root, args)
        elif method == 'engineering_refresh':
            from .engineering_actions import refresh
            result = refresh(root)
        elif method == 'discrete_view':
            from .discretization import view_selection
            result = view_selection(root, args)
        else: raise ValueError('未知几何请求。')
    except NativeCapacityUnavailable as exc:
        result = dict(ok=False, pending=True, summary=str(exc), error_type=type(exc).__name__,
                      reason=dict(code=exc.code, retryable=True, retry_after_seconds=5))
    except Exception as exc:
        result = dict(ok=False, summary=str(exc), error_type=type(exc).__name__)
    sys.stdout.buffer.write((json.dumps(result, ensure_ascii=False) + '\n').encode('utf-8'))


def _engine_exit_path(state: dict) -> Path | None:
    """Keep an exit receipt bound to a managed runtime and creation identity."""
    identity = state.get('process_identity')
    provider_name = state.get('provider') or 'native'
    if (not state.get('runtime_base')
            or not re.fullmatch(r'[a-zA-Z0-9_-]{1,128}', str(state.get('runtime_id') or ''))
            or not isinstance(identity, dict) or not identity.get('created_token')):
        return None
    try:
        spec = providers().get(provider_name)
        base = Path(state['runtime_base']).resolve()
        if not spec or not _managed_runtime_matches(state, spec):
            return None
        return base / 'process-exits' / (state['runtime_id'] + '.json')
    except (OSError, ValueError, TypeError):
        return None


def _windows_exit_observation(kernel, handle) -> dict:
    """Read the standard exit code only after this same handle is signalled."""
    import ctypes
    from ctypes import wintypes
    try:
        code = wintypes.DWORD()
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
            return dict(exit_code=None, exit_code_diagnostic=dict(
                operation='GetExitCodeProcess', winerror=ctypes.get_last_error()))
        return dict(exit_code=code.value, exit_code_hex=f'0x{code.value:08x}')
    except Exception as error:
        return dict(exit_code=None, exit_code_diagnostic=dict(
            operation='GetExitCodeProcess', error_type=type(error).__name__, message=str(error)))


def _record_engine_exit(state: dict, fields: dict) -> dict:
    observation = dict(fields, observed_at=time.time(), provider=state.get('provider'),
        pid=state.get('pid'), runtime_id=state.get('runtime_id'),
        process_identity=state.get('process_identity'),
        interpretation='Standard process exit observation; the exit code alone does not identify a crash root cause.')
    target = _engine_exit_path(state)
    if target:
        try:
            atomic_json(target, observation)
            observation['receipt_path'] = str(target)
        except OSError as error:
            observation['exit_receipt_diagnostic'] = dict(error_type=type(error).__name__, message=str(error))
    return observation


def watch_engine():
    """One low-cost desktop observer bound to an OS process incarnation.

    Windows holds a synchronization handle, so a recycled PID cannot revive
    the old receipt. Closing the parent's input pipe stops only this observer.
    No signal, terminate call, process-wide scan or recurring shell is used.
    """
    state = json.loads(sys.stdin.buffer.readline().decode('utf-8-sig'))

    def publish(status, **fields):
        # This line protocol remains decodable even when an external caller
        # starts Windows Python without UTF-8 mode and paths contain Chinese.
        print(json.dumps(dict(status=status, **fields), ensure_ascii=True), flush=True)

    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.PeekNamedPipe.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
            ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        import msvcrt
        parent_input = msvcrt.get_osfhandle(sys.stdin.fileno())

        def parent_closed():
            available = wintypes.DWORD()
            # Query only this observer's own parent pipe. No blocking daemon
            # reader may survive into interpreter shutdown after engine exit.
            if not kernel.PeekNamedPipe(parent_input, None, 0, None, ctypes.byref(available), None):
                return True
            if available.value:
                return not os.read(sys.stdin.fileno(), min(available.value, 4096))
            return False

        handle = kernel.OpenProcess(0x100000 | 0x1000, False, state.get('pid') or 0)
        if not handle:
            publish('stopped')
            return
        try:
            if not engine_process_alive(state) or kernel.WaitForSingleObject(handle, 0) != 258:
                publish('stopped')
                return
            publish('verified')
            while not parent_closed():
                outcome = kernel.WaitForSingleObject(handle, 500)
                if outcome != 258:
                    if outcome == 0:
                        observation = _record_engine_exit(state, _windows_exit_observation(kernel, handle))
                        publish('stopped', **observation)
                    else:
                        publish('unknown')
                    return
        finally:
            kernel.CloseHandle(handle)
    else:
        import select

        def parent_closed():
            readable, _, _ = select.select([sys.stdin.fileno()], [], [], 0)
            return bool(readable) and not os.read(sys.stdin.fileno(), 4096)

        if not engine_process_alive(state):
            publish('stopped')
            return
        publish('verified')
        while not parent_closed():
            if not engine_process_alive(state):
                publish('stopped')
                return
            time.sleep(.5)


if __name__ == '__main__':
    if sys.argv[1:] == ['--watch-engine']:
        watch_engine()
    else:
        main()
