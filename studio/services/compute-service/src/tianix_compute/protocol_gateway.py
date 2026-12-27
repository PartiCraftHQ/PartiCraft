"""Public-protocol transport ledger and read-only desktop presentation adapter.

The upstream owns validation, idempotency, numerical execution, state, events
and results. This index only reconnects public IDs to local projects because
the protocol intentionally has no global job-list endpoint.
"""
from copy import deepcopy
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import socket
import struct
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlsplit
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4
from zipfile import BadZipFile

from tianix_solver_sdk.result_fields import default_result_field
from tianix_solver_sdk.integration import (
    SolverIntegrationClient,
    SolverIntegrationError,
    ensure_loopback_no_proxy,
    normalize_loopback_url,
)
import tianix_solver_sdk.solver_discovery as _solver_discovery
from tianix_solver_sdk.solver_discovery import (
    build_cuda_runtime_missing_payload,
    build_solver_not_installed_payload,
    build_solver_subprocess_env,
    build_unified_solver_command,
    diagnose_local_cuda_runtime,
    discover_unified_solver_entry,
    inject_shared_cuda_env,
    looks_like_cuda_runtime_missing_text,
)

_ORIG_PG_DISCOVER_ENTRY = discover_unified_solver_entry
from tianix_solver_api.legacy_results import LegacyResults
from tianix_adapter_sdk.job_query import date_interval, timestamp
from .store import _safe_is_relative_to, read, write


ACTIVE = {'queued', 'preparing', 'running', 'finalizing', 'pause_requested', 'paused', 'cancel_requested'}
TERMINAL = {'succeeded', 'failed', 'cancelled', 'interrupted'}
TERMINAL_ALL = TERMINAL | {'completed'}
SNAPSHOT_ASSET_KEYS = frozenset({'mesh', 'file', 'motion_file', 'pose_file'})
_NO_PROXY_OPENER = build_opener(ProxyHandler({}))
DISPLAY_POINT_BUDGET = 200_000
DISPLAY_BYTE_BUDGET = 8 * 1024 * 1024
BINARY_POINT_BUDGET = 25_000_000
BINARY_BYTE_BUDGET = 536_870_912
OCTREE_FRAME_CACHE_SLOTS = 64
OCTREE_FRAME_CACHE_MAX_BYTES = 64 * 1024 * 1024
SNAPSHOT_DIR_CACHE_TTL_S = 15.0
ACTIVE_REFRESH_TTL_S = 1.5
SUPPORT_FIELDS = {'position', 'positions', 'reference_position', 'initial_position',
                  'particle_id', 'entity_id', 'id', 'volume', 'size', 'particle_size',
                  'radius', 'diameter', 'body_id', 'material_id'}
_SINGLE_THREAD_BLAS_ENV = (
    ('OPENBLAS_NUM_THREADS', '1'),
    ('OMP_NUM_THREADS', '1'),
    ('MKL_NUM_THREADS', '1'),
    ('NUMEXPR_NUM_THREADS', '1'),
)


def _strip_inline_edges_from_domain(domain: object) -> bool:
    if not isinstance(domain, dict):
        return False
    grid = domain.get('grid')
    if isinstance(grid, dict) and 'edges_m' in grid:
        grid.pop('edges_m', None)
        return True
    return False


def _strip_inline_edges_from_summary(summary: object) -> bool:
    if not isinstance(summary, dict):
        return False
    changed = False
    if _strip_inline_edges_from_domain(summary.get('computational_domain')):
        changed = True
    grid = summary.get('grid')
    if isinstance(grid, dict) and 'edges_m' in grid:
        grid.pop('edges_m', None)
        changed = True
    return changed


def unpack_pcbf_v1(payload: bytes | bytearray | memoryview) -> tuple[dict, dict]:
    """Zero-copy unpack of PCBF v1 binary stream (16-byte aligned header + typed buffers)."""
    import numpy as np

    buf = memoryview(payload)
    if len(buf) < 12:
        raise ValueError('PCBF 二进制载荷长度不足 12 字节帧头。')
    magic, ver, _flags, padded_header_len = struct.unpack_from('<4sHHI', buf, 0)
    if magic != b'PCBF' or ver != 1:
        raise ValueError(f'不支持的 PCBF 帧头：magic={magic!r}, version={ver}')
    data_offset = 12 + int(padded_header_len)
    if data_offset > len(buf):
        raise ValueError('PCBF 头部长度超出载荷边界。')
    header = json.loads(bytes(buf[12:data_offset]).decode('utf-8'))
    arrays: dict[str, np.ndarray] = {}
    for entry in header.get('buffers') or ():
        if not isinstance(entry, dict):
            continue
        name = str(entry['name'])
        dtype = np.dtype(entry['dtype'])
        shape = tuple(int(dim) for dim in entry['shape'])
        offset = int(entry['offset'])
        nbytes = int(entry['nbytes'])
        if offset < 0 or nbytes < 0 or data_offset + offset + nbytes > len(buf):
            raise ValueError(f'PCBF 缓冲区 {name} 偏移或字节数越界。')
        count = nbytes // dtype.itemsize if dtype.itemsize > 0 else 0
        arr = np.frombuffer(buf, dtype=dtype, count=count, offset=data_offset + offset)
        arrays[name] = arr.reshape(shape)
    return header, arrays


def _pack_mpb1_packet(meta: dict, binary_payload: bytes | bytearray | memoryview) -> bytes:
    meta_bytes = json.dumps(meta, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
    bin_bytes = bytes(binary_payload)
    return b'MPB1' + struct.pack('<II', len(meta_bytes), len(bin_bytes)) + meta_bytes + bin_bytes


def _octree_topology_digest(leaf_lower_m, leaf_size_m) -> str:
    import numpy as np

    lo = np.ascontiguousarray(leaf_lower_m, dtype='<f4')
    sz = np.ascontiguousarray(leaf_size_m, dtype='<f4')
    digest = hashlib.sha256()
    digest.update(lo.tobytes())
    digest.update(sz.tobytes())
    return digest.hexdigest()[:16]


def _resolve_leaf_grid_kind(raw_kind: object, max_level: int) -> str:
    if raw_kind is None:
        norm = 'octree'
    else:
        norm = str(raw_kind).strip().lower()
        if not norm:
            norm = 'octree'
    if norm == 'rectilinear':
        norm = 'orthogonal'
    if int(max_level) == 0 and norm in ('uniform', 'orthogonal'):
        return norm
    return 'octree'


def _pid_alive(pid: object) -> bool:
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x100000 | 0x1000, False, pid)
        if not handle:
            return ctypes.get_last_error() == 5
        try:
            return kernel.WaitForSingleObject(handle, 0) == 258
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _probe_upstream_ready(base_url: str, token: str, timeout: float = 1.2) -> bool:
    clean_url = normalize_loopback_url(base_url).rstrip('/')
    if not clean_url:
        return False
    parsed = urlsplit(clean_url)
    if parsed.port in (1, 9):
        return False
    req = Request(
        clean_url + '/solver/v1/protocol',
        method='GET',
        headers={'Authorization': 'Bearer ' + (token or '')},
    )
    try:
        with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode('utf-8'))
            return isinstance(data, dict) and bool(data.get('version') or data.get('protocol_version'))
    except (HTTPError, URLError, OSError, ValueError, UnicodeError):
        return False


def _port_accepting_tcp(port: int) -> bool:
    if port <= 0 or port > 65535:
        return False
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=0.25):
            return True
    except OSError:
        return False


def _load_structured_case(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        raw = path.read_text(encoding='utf-8-sig')
    except (OSError, UnicodeDecodeError):
        return None
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    except ValueError:
        pass
    try:
        import yaml
        parsed = yaml.safe_load(raw)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _extract_max_rms_speed(raw_rms) -> float | None:
    vals: list[float] = []
    if isinstance(raw_rms, (list, tuple)):
        for item in raw_rms:
            if not isinstance(item, bool) and isinstance(item, (int, float)) and math.isfinite(float(item)):
                vals.append(abs(float(item)))
    elif isinstance(raw_rms, dict):
        for item in raw_rms.values():
            if not isinstance(item, bool) and isinstance(item, (int, float)) and math.isfinite(float(item)):
                vals.append(abs(float(item)))
    if vals:
        return max(vals)
    return None


def _normalize_progress_diagnostics(job, status):
    raw_prog = job.get('progress') if isinstance(job.get('progress'), dict) else {}
    raw = raw_prog.get('diagnostics')
    is_phase_eq = raw_prog.get('phase') == 'equilibrating'
    if not isinstance(raw, dict):
        if not is_phase_eq:
            return raw
        diag = {'native_stage': 'equilibrating'}
    else:
        diag = dict(raw)
        if is_phase_eq:
            diag.setdefault('native_stage', 'equilibrating')
    if 'physical_time' not in diag and not isinstance(diag.get('time_s'), bool) and isinstance(diag.get('time_s'), (int, float)):
        diag['physical_time'] = {'value': float(diag['time_s']), 'unit': 's'}
    if 'total_time' not in diag and not isinstance(diag.get('end_time_s'), bool) and isinstance(diag.get('end_time_s'), (int, float)):
        diag['total_time'] = {'value': float(diag['end_time_s']), 'unit': 's'}
    if 'time_step' not in diag and not isinstance(diag.get('dt_s'), bool) and isinstance(diag.get('dt_s'), (int, float)):
        diag['time_step'] = {'value': float(diag['dt_s']), 'unit': 's'}
    if 'elapsed_seconds' not in diag and not isinstance(diag.get('wall_seconds'), bool) and isinstance(diag.get('wall_seconds'), (int, float)) and diag['wall_seconds'] >= 0:
        diag['elapsed_seconds'] = float(diag['wall_seconds'])

    eq_t: float | None = None
    raw_eq_t = diag.get('equilibrium_time_s')
    if not isinstance(raw_eq_t, bool) and isinstance(raw_eq_t, (int, float)) and math.isfinite(float(raw_eq_t)):
        eq_t = float(raw_eq_t)
        diag['equilibrium_time_s'] = eq_t
        if 'equilibrium_time' not in diag:
            diag['equilibrium_time'] = {'value': eq_t, 'unit': 's'}

    eq_end: float | None = None
    raw_eq_end = diag.get('equilibrium_end_s')
    if not isinstance(raw_eq_end, bool) and isinstance(raw_eq_end, (int, float)) and math.isfinite(float(raw_eq_end)):
        eq_end = float(raw_eq_end)
        diag['equilibrium_end_s'] = eq_end
        if 'equilibrium_total_time' not in diag:
            diag['equilibrium_total_time'] = {'value': eq_end, 'unit': 's'}

    raw_eq_dt = diag.get('equilibrium_dt_s')
    if not isinstance(raw_eq_dt, bool) and isinstance(raw_eq_dt, (int, float)) and math.isfinite(float(raw_eq_dt)):
        eq_dt = float(raw_eq_dt)
        diag['equilibrium_dt_s'] = eq_dt
        if 'equilibrium_time_step' not in diag:
            diag['equilibrium_time_step'] = {'value': eq_dt, 'unit': 's'}

    raw_eq_step = diag.get('equilibrium_step')
    if type(raw_eq_step) in (int, float) and math.isfinite(raw_eq_step):
        diag['equilibrium_step'] = int(raw_eq_step)

    raw_eq_retries = diag.get('equilibrium_retries')
    if type(raw_eq_retries) in (int, float) and math.isfinite(raw_eq_retries):
        diag['equilibrium_retries'] = int(raw_eq_retries)

    raw_eq_damp = diag.get('equilibrium_damping_per_s')
    if not isinstance(raw_eq_damp, bool) and isinstance(raw_eq_damp, (int, float)) and math.isfinite(float(raw_eq_damp)):
        diag['equilibrium_damping_per_s'] = float(raw_eq_damp)

    raw_max_rms = diag.get('equilibrium_max_rms_speed_m_s')
    if not isinstance(raw_max_rms, bool) and isinstance(raw_max_rms, (int, float)) and math.isfinite(float(raw_max_rms)):
        diag['equilibrium_max_rms_speed_m_s'] = float(raw_max_rms)
    else:
        computed_rms = _extract_max_rms_speed(diag.get('equilibrium_rms_speeds_m_s'))
        if computed_rms is not None:
            diag['equilibrium_max_rms_speed_m_s'] = computed_rms

    eq_frac: float | None = None
    for f_key in ('equilibrium_fraction', 'equilibrium_progress_fraction'):
        cand_f = diag.get(f_key)
        if not isinstance(cand_f, bool) and isinstance(cand_f, (int, float)) and math.isfinite(float(cand_f)):
            eq_frac = min(1.0, max(0.0, float(cand_f)))
            break
    if eq_frac is None and eq_t is not None and eq_end is not None and eq_end > 0.0:
        eq_frac = min(1.0, max(0.0, eq_t / eq_end))
    if eq_frac is not None:
        diag['equilibrium_fraction'] = eq_frac
        diag['equilibrium_progress_fraction'] = eq_frac

    if diag.get('native_stage') == 'equilibrating':
        diag['eta_seconds'] = None
    else:
        fraction = raw_prog.get('fraction')
        if 'eta_seconds' not in diag and status == 'running':
            elapsed = diag.get('elapsed_seconds')
            if isinstance(elapsed, (int, float)) and elapsed > 0 and isinstance(fraction, (int, float)) and 0.001 < fraction < 1.0:
                diag['eta_seconds'] = round(float(elapsed) * (1.0 - float(fraction)) / float(fraction))
    return diag


def _stale_observation(old, new):
    if not old:
        return False
    before = (old.get('progress') or {}).get('diagnostics') or {}
    after = (new.get('progress') or {}).get('diagnostics') or {}
    prev, curr = before.get('attempt'), after.get('attempt')
    if type(prev) is int and type(curr) is int and prev != curr:
        return curr < prev
    if old['status'] in TERMINAL_ALL:
        return True
    if new['status'] in TERMINAL_ALL:
        return False
    if old['status'] == 'cancel_requested' and new['status'] != 'cancel_requested':
        return True
    if type(prev) is int and prev == curr:
        for key in ('event_seq', 'last_event_seq'):
            if type(old.get(key)) is int and type(new.get(key)) is int:
                return new[key] < old[key]
        if before.get('heartbeat_at') and after.get('heartbeat_at'):
            try:
                return datetime.fromisoformat(after['heartbeat_at']) < datetime.fromisoformat(before['heartbeat_at'])
            except (TypeError, ValueError):
                pass
    return False


class ProtocolGateway:
    def __init__(self, root: Path, upstream: str, token: str, legacy_root: Path | None = None):
        self.root = Path(root)
        self.path = self.root / 'solver-public-index.json'
        self.upstream = normalize_loopback_url(upstream)
        self.token = token
        self.lock = threading.RLock()
        self._tls = threading.local()
        self._recovery_lock = threading.Lock()
        self._last_autostart_monotonic = 0.0
        self._last_autostart_exit_code = None
        self._autostart_process = None
        self._active_cuda_signature = None
        self._last_autostart_cuda_signature = None
        self._sync_shared_cuda_env()
        self.rigid_geometry_cache = {}
        self.rigid_pose_cache = {}
        self._ensure_runtime_caches()
        self.index = read(self.path,
                          dict(workspaces={}, validations={}, jobs={}, descriptors=[]))
        if not isinstance(self.index, dict):
            self.index = dict(workspaces={}, validations={}, jobs={}, descriptors=[])
        for req_k, default_v in (('workspaces', {}), ('validations', {}), ('jobs', {}), ('descriptors', [])):
            if not isinstance(self.index.get(req_k), type(default_v)):
                self.index[req_k] = deepcopy(default_v)
        self.legacy = LegacyResults(legacy_root or self.root.parent / 'solver')
        self.manifests = self.root / 'solver-public-manifests'
        # Result manifests and legacy inline octree edges_m arrays can be tens
        # of megabytes each. Strip legacy edges_m and persist a slim index.
        moved = False
        for identity, record in self.index['jobs'].items():
            if not isinstance(record, dict):
                continue
            if 'manifest' in record:
                self._store_manifest(identity, record, record.pop('manifest'))
                moved = True
            if _strip_inline_edges_from_summary(record.get('input_summary')):
                moved = True
            if _strip_inline_edges_from_domain(record.get('computational_domain')):
                moved = True
        if moved:
            write(self.root / 'solver-public-index.json', self.index)
        self.heal_runtime_state()

    def _ensure_runtime_caches(self) -> None:
        if not hasattr(self, 'lock') or self.lock is None:
            self.lock = threading.RLock()
        if not hasattr(self, '_octree_frame_cache'):
            self._octree_frame_cache: dict[tuple[str, str], dict] = {}
        if not hasattr(self, '_octree_boxes_cache'):
            self._octree_boxes_cache: dict[tuple[str, str], dict] = {}
        if not hasattr(self, '_no_octree_artifacts'):
            self._no_octree_artifacts: dict[tuple[str, str], bool] = {}
        if not hasattr(self, '_static_topo_cache'):
            self._static_topo_cache: dict[tuple[str, str], dict | None] = {}
        if not hasattr(self, '_snapshot_dir_cache'):
            self._snapshot_dir_cache: dict[tuple[str, str, str], tuple[float, Path | None]] = {}
        if not hasattr(self, '_ws_subdirs_cache'):
            self._ws_subdirs_cache: dict[str, tuple[float, tuple[Path, ...]]] = {}
        if not hasattr(self, '_legacy_jobs_cache'):
            self._legacy_jobs_cache: tuple[tuple[int, int], list[dict]] | None = None
        if not hasattr(self, '_active_refresh_lock'):
            self._active_refresh_lock = threading.Lock()
        if not hasattr(self, '_active_refresh_inflight'):
            self._active_refresh_inflight: threading.Event | None = None
        if not hasattr(self, '_active_refresh_at'):
            self._active_refresh_at: float = 0.0
        if not hasattr(self, '_active_refresh_records'):
            self._active_refresh_records: dict[str, tuple[dict, SolverIntegrationError | None]] = {}
        if not hasattr(self, '_active_refresh_discovery_sig'):
            self._active_refresh_discovery_sig: tuple = ()

    def _invalidate_active_refresh(self, identity: str | None = None) -> None:
        self._ensure_runtime_caches()
        with self._active_refresh_lock:
            self._active_refresh_at = 0.0
            if identity is not None:
                self._active_refresh_records.pop(identity, None)
            else:
                self._active_refresh_records.clear()

    def _endpoint_discovery_signature(self) -> tuple:
        sig: list[tuple[str, int, int]] = []
        for state_dir in self._candidate_solver_state_dirs():
            for name in ('endpoint.json', 'server.json', 'port.json', 'service.port', 'service.token'):
                cand = state_dir / name
                try:
                    st = cand.stat()
                    sig.append((str(cand), int(st.st_mtime_ns), int(st.st_size)))
                except OSError:
                    continue
        return tuple(sig)

    def _candidate_solver_state_dirs(self) -> list[Path]:
        dirs: list[Path] = []
        env_storage = os.environ.get('TIANIX_MPM_STORAGE_DIR')
        if env_storage:
            dirs.append(Path(env_storage))
        root = getattr(self, 'root', None)
        if root is not None:
            parent = root.parent
            for rel in ('solver-runtime', 'solver-mpm-2.0.0', 'solver-mpm-2.0.0/service', 'solver', 'solver/service'):
                dirs.append(parent / rel)
        seen: set[str] = set()
        unique: list[Path] = []
        for d in dirs:
            key = os.path.normcase(str(d))
            if key not in seen:
                seen.add(key)
                unique.append(d)
        return unique

    def heal_runtime_state(self) -> dict:
        """Clean stale port/PID/lock remnants from overwrite installs or force-killed .exe."""
        cleaned_files: list[str] = []
        discovered_endpoints: list[str] = []
        discovered_tokens: list[str] = []
        for state_dir in self._candidate_solver_state_dirs():
            if not state_dir.is_dir():
                continue
            tok_file = state_dir / 'service.token'
            if tok_file.is_file():
                try:
                    tok_text = tok_file.read_text(encoding='utf-8').strip()
                    if tok_text and tok_text not in discovered_tokens:
                        discovered_tokens.append(tok_text)
                except OSError:
                    pass
            meta_candidates = [
                state_dir / name
                for name in ('endpoint.json', 'server.json', 'port.json', 'service.port', 'pid.lock', 'server.pid', 'mpm.pid', 'solver.pid')
            ]
            for extra_pid in state_dir.glob('*.pid'):
                if extra_pid not in meta_candidates:
                    meta_candidates.append(extra_pid)
            for meta_path in meta_candidates:
                if not meta_path.is_file():
                    continue
                meta_name = meta_path.name
                stale = False
                url_cand = ''
                tok_cand = ''
                try:
                    raw = meta_path.read_text(encoding='utf-8').strip()
                    if raw.startswith('{'):
                        doc = json.loads(raw)
                        pid_val = doc.get('pid')
                        exe_val = doc.get('executable')
                        if pid_val is not None and not _pid_alive(pid_val):
                            stale = True
                        elif isinstance(exe_val, str) and exe_val and Path(exe_val).is_absolute() and not Path(exe_val).is_file():
                            stale = True
                        else:
                            if isinstance(doc.get('url'), str) and doc['url'].strip():
                                url_cand = normalize_loopback_url(doc['url'])
                            elif isinstance(doc.get('port'), int) and 1 <= doc['port'] <= 65535:
                                url_cand = f"http://127.0.0.1:{doc['port']}"
                            raw_tok = doc.get('token') or doc.get('api_key')
                            if isinstance(raw_tok, str) and raw_tok.strip():
                                tok_cand = raw_tok.strip()
                    elif meta_name.endswith('.pid') or meta_name == 'pid.lock':
                        if raw.isdigit() and not _pid_alive(int(raw)):
                            stale = True
                    elif meta_name == 'service.port' and raw.isdigit():
                        port_num = int(raw)
                        if 1 <= port_num <= 65535 and _port_accepting_tcp(port_num):
                            url_cand = f'http://127.0.0.1:{port_num}'
                        else:
                            stale = True
                except (OSError, ValueError, TypeError):
                    stale = True
                if stale:
                    try:
                        meta_path.unlink(missing_ok=True)
                        cleaned_files.append(str(meta_path))
                    except OSError:
                        pass
                else:
                    if url_cand and url_cand not in discovered_endpoints:
                        discovered_endpoints.append(url_cand)
                    if tok_cand and tok_cand not in discovered_tokens:
                        discovered_tokens.append(tok_cand)
            lock_candidates = [state_dir / '.worker.lock']
            for pattern in ('jobs/*/.worker.lock', 'workspaces/*/jobs/*/.worker.lock'):
                try:
                    lock_candidates.extend(state_dir.glob(pattern))
                except OSError:
                    pass
            for lock_file in lock_candidates:
                if not lock_file.is_file():
                    continue
                try:
                    if lock_file.stat().st_size == 0:
                        unlocked = False
                        with lock_file.open('r+b') as stream:
                            if os.name == 'nt':
                                import msvcrt
                                try:
                                    stream.seek(0)
                                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                                    stream.seek(0)
                                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                                    unlocked = True
                                except OSError:
                                    unlocked = False
                            else:
                                unlocked = True
                        if unlocked:
                            lock_file.unlink(missing_ok=True)
                            cleaned_files.append(str(lock_file))
                except OSError:
                    pass
        env_up = os.environ.get('TIANIX_MPM_UPSTREAM') or os.environ.get('TIANIX_SOLVER_URL')
        if env_up:
            norm_env = normalize_loopback_url(env_up)
            if norm_env and norm_env not in discovered_endpoints:
                discovered_endpoints.append(norm_env)
        env_tok = os.environ.get('TIANIX_MPM_UPSTREAM_KEY') or os.environ.get('TIANIX_SOLVER_KEY')
        if env_tok and env_tok not in discovered_tokens:
            discovered_tokens.append(env_tok)
        return dict(
            cleaned_files=cleaned_files,
            discovered_endpoints=discovered_endpoints,
            discovered_tokens=discovered_tokens,
        )

    def _is_local_loopback_upstream(self) -> bool:
        for env_key in ('TIANIX_SOLVER_URL', 'TIANIX_MPM_UPSTREAM'):
            raw = (os.environ.get(env_key) or '').strip()
            if raw:
                host = (urlsplit(raw).hostname or '').lower()
                if host and host not in ('127.0.0.1', 'localhost', '::1'):
                    return False
        parsed = urlsplit(normalize_loopback_url(self.upstream))
        return (parsed.hostname or '').lower() in ('127.0.0.1', 'localhost', '::1')

    def _sync_shared_cuda_env(self) -> dict | None:
        """Dynamically re-probe shared-cuda on disk and inject latest ASCII-safe CUDA env without restart."""
        layout = inject_shared_cuda_env(os.environ, update_os_environ=True)
        new_sig = layout['signature'] if layout is not None else None
        if new_sig != self._active_cuda_signature:
            self._active_cuda_signature = new_sig
            # Newly installed/updated CUDA runtime immediately invalidates prior startup failure cooldowns.
            self._last_autostart_monotonic = 0.0
            self._last_autostart_exit_code = None
        return layout

    def discover_local_solver_entry(self, *, env=None, runtime_root=None) -> Path | None:
        active_env = os.environ if env is None else env
        rt_val = runtime_root
        if rt_val is None:
            runtime_raw = active_env.get('PARTICRAFT_RUNTIME_ROOT')
            rt_val = Path(runtime_raw) if runtime_raw else None
        fn = (
            discover_unified_solver_entry
            if discover_unified_solver_entry is not _ORIG_PG_DISCOVER_ENTRY
            else _solver_discovery.discover_unified_solver_entry
        )
        return fn(
            env=active_env,
            runtime_root=rt_val,
        )

    def build_local_solver_not_installed_payload(self) -> dict:
        return build_solver_not_installed_payload(
            env=os.environ,
            code='SOLVER_NOT_INSTALLED',
        )

    def diagnose_local_cuda(self) -> dict:
        if not self._is_local_loopback_upstream():
            return {
                'ready': True,
                'status': 'remote',
                'cuda_status': 'remote',
                'nvidia_gpu_detected': False,
                'requires_user_confirmation': False,
            }
        runtime_raw = os.environ.get('PARTICRAFT_RUNTIME_ROOT')
        entry = self.discover_local_solver_entry()
        return diagnose_local_cuda_runtime(
            env=os.environ,
            runtime_root=Path(runtime_raw) if runtime_raw else None,
            solver_entry=entry,
        )

    def _stop_autostart_process(self) -> bool:
        proc = self._autostart_process
        self._autostart_process = None
        if proc is None:
            return False
        if proc.poll() is not None:
            return False
        try:
            proc.terminate()
            proc.wait(timeout=3.0)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except Exception:
                pass
        return True

    def refresh_runtime_environment(self, *, restart_upstream: bool = False) -> dict:
        """Hot-activate newly downloaded shared CUDA and reconnect/restart local upstream without restarting host."""
        with self._recovery_lock:
            layout = self._sync_shared_cuda_env()
            self._last_autostart_monotonic = 0.0
            self._last_autostart_exit_code = None
            stopped_stale = False
            if self._autostart_process is not None and self._autostart_process.poll() is None:
                if restart_upstream or self._last_autostart_cuda_signature != self._active_cuda_signature:
                    stopped_stale = self._stop_autostart_process()
            upstream_ready = self._recover_upstream_locked()
            if upstream_ready:
                try:
                    descriptors = self.client(timeout=4.0).solvers()['solvers']
                    self.observe('GET', '/solver/v1/solvers', {}, {'solvers': descriptors})
                except Exception:
                    pass
            return {
                'ok': True,
                'cuda_active': layout is not None,
                'cuda_runtime': layout['runtime_dir'] if layout is not None else None,
                'cuda_path': layout['cuda_path'] if layout is not None else os.environ.get('CUDA_PATH'),
                'cuda_bin': layout['cuda_bin'] if layout is not None else os.environ.get('UNIFIED_CUDA_BIN'),
                'cuda_signature': self._active_cuda_signature,
                'restarted_upstream': stopped_stale,
                'upstream': self.upstream,
                'upstream_ready': upstream_ready,
                'restart_required': False,
            }

    def _try_autostart_upstream(self) -> bool:
        if os.environ.get('TIANIX_DISABLE_UPSTREAM_AUTOSTART') == '1':
            return False
        if not self._is_local_loopback_upstream():
            return False
        self._sync_shared_cuda_env()
        parsed = urlsplit(self.upstream)
        port = parsed.port or 18789
        if port in (1, 9) or (parsed.hostname or '') not in ('127.0.0.1', 'localhost', '::1'):
            return False
        now_m = time.monotonic()
        if (
            now_m - self._last_autostart_monotonic < 8.0
            and self._last_autostart_cuda_signature == self._active_cuda_signature
        ):
            return False
        launcher_cmd: list[str] | None = None
        storage_dir = Path(os.environ.get('TIANIX_MPM_STORAGE_DIR') or (self.root.parent / 'solver-mpm-2.0.0' / 'service'))
        runtime_raw = os.environ.get('PARTICRAFT_RUNTIME_ROOT')
        candidate_entry = discover_unified_solver_entry(
            env=os.environ,
            runtime_root=Path(runtime_raw) if runtime_raw else None,
        )
        if candidate_entry is None or not self.token:
            return False
        if _port_accepting_tcp(port):
            return False
        storage_dir.mkdir(parents=True, exist_ok=True)
        env = build_solver_subprocess_env(
            os.environ,
            extra={'TIANIX_MPM_UPSTREAM_KEY': self.token},
        )
        launcher_cmd = build_unified_solver_command(
            candidate_entry,
            [
                'serve',
                '--root',
                str(storage_dir),
                '--port',
                str(port),
                '--token-env',
                'TIANIX_MPM_UPSTREAM_KEY',
            ],
            env=env,
        )
        self._last_autostart_monotonic = now_m
        self._last_autostart_cuda_signature = self._active_cuda_signature
        self._last_autostart_exit_code = None
        log_dir = self.root.parent / 'logs'
        log_dir.mkdir(parents=True, exist_ok=True)
        try:
            with (log_dir / 'mpm-autostart.log').open('ab') as log_stream:
                proc = subprocess.Popen(
                    launcher_cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=log_stream,
                    stderr=log_stream,
                    env=env,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                )
            self._autostart_process = proc
        except OSError:
            return False
        target_url = f'http://127.0.0.1:{port}'
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            rc = proc.poll()
            if rc is not None:
                self._last_autostart_exit_code = int(rc)
                return False
            if _probe_upstream_ready(target_url, self.token, timeout=0.6):
                self.upstream = target_url
                return True
            time.sleep(0.15)
        return False

    def _recover_upstream_locked(self) -> bool:
        self._sync_shared_cuda_env()
        self.upstream = normalize_loopback_url(self.upstream)
        parsed = urlsplit(self.upstream)
        if parsed.port in (1, 9):
            return False
        if (
            self._autostart_process is not None
            and self._autostart_process.poll() is None
            and self._active_cuda_signature is not None
            and self._last_autostart_cuda_signature != self._active_cuda_signature
        ):
            self._stop_autostart_process()
        if _probe_upstream_ready(self.upstream, self.token, timeout=0.8):
            return True
        healed = self.heal_runtime_state()
        urls = [self.upstream]
        for u in healed['discovered_endpoints']:
            if u not in urls:
                urls.append(u)
        tokens = [self.token]
        for t in healed['discovered_tokens']:
            if t and t not in tokens:
                tokens.append(t)
        for cand_url in urls:
            for cand_tok in tokens:
                if _probe_upstream_ready(cand_url, cand_tok, timeout=0.8):
                    self.upstream = normalize_loopback_url(cand_url)
                    self.token = cand_tok
                    return True
        return self._try_autostart_upstream()

    def _recover_upstream(self) -> bool:
        with self._recovery_lock:
            return self._recover_upstream_locked()

    def _store_manifest(self, identity, record, manifest):
        write(self.manifests / (identity + '.json'), manifest)
        record['manifest_summary'] = dict(
            has_datasets=bool(manifest.get('datasets')),
            artifact_ids=[artifact['artifact_id'] for artifact in manifest.get('artifacts', [])])

    def _stored_manifest(self, identity):
        return read(self.manifests / (identity + '.json'), {})

    def client(self, workspace='', *, timeout: float | None = None, retry_delays=None):
        tls = getattr(self, '_tls', None)
        fast = bool(getattr(tls, 'fast_list', False)) if tls is not None else False
        if timeout is not None:
            eff_timeout = timeout
        elif fast:
            eff_timeout = 2.5
        else:
            eff_timeout = 30.0
        if retry_delays is not None:
            eff_delays = list(retry_delays)
        elif fast:
            eff_delays = []
        else:
            eff_delays = [0.05, 0.15]
        return SolverIntegrationClient(self.upstream, self.token, workspace, timeout=eff_timeout,
                                       validation_timeout=600 if timeout is None and not fast else eff_timeout,
                                       retry_delays=eff_delays)

    def observe(self, method, path, request, response, *, workspace='', title=''):
        """Called only after a successful upstream response, before host delivery."""
        route = urlsplit(path).path
        invalidated_job: str | None = None
        with self.lock:
            if route == '/solver/v1/solvers' and method == 'GET':
                self.index['descriptors'] = response['solvers']
            elif route == '/solver/v1/workspaces' and method == 'POST':
                self.index['workspaces'][response['workspace_id']] = dict(response,
                    local_directory=request.get('local_directory'))
            elif route == '/solver/v1/validations' and method == 'POST':
                val_entry = dict(workspace_id=request['workspace_id'], response=response)
                if isinstance(request.get('document'), dict):
                    val_entry['document'] = deepcopy(request['document'])
                self.index['validations'][response['validation_id']] = val_entry
            elif route == '/solver/v1/jobs' and method == 'POST' or (
                method == 'GET' and route.startswith('/solver/v1/jobs/') and len(route.split('/')) == 5
            ) or (method == 'POST' and route.endswith('/commands')):
                identity = response['job_id']
                previous = self.index['jobs'].get(identity, {})
                if route != '/solver/v1/jobs' and unquote(route.split('/')[4]) != identity:
                    raise ValueError('作业响应与所请求的作业不一致。')
                owner = previous.get('workspace_id') or workspace
                if owner and (response.get('workspace_id', owner) != owner or (workspace and workspace != owner)):
                    raise SolverIntegrationError(403, dict(code='WORKSPACE_MISMATCH', message='作业工作区不一致。'))
                if _stale_observation(previous.get('response'), response):
                    return
                self.index['jobs'][identity] = dict(previous, response=response,
                    workspace_id=response.get('workspace_id') or previous.get('workspace_id') or workspace,
                    title=unquote(title).strip() or previous.get('title') or '物质点模拟',
                    observed_at=datetime.now(timezone.utc).isoformat())
                if method == 'POST':
                    invalidated_job = identity
            elif method == 'GET' and route.startswith('/solver/v1/jobs/') and route.endswith('/results'):
                identity = unquote(route.split('/')[4])
                if response.get('job_id', identity) != identity:
                    raise ValueError('结果清单与请求的作业不一致。')
                if identity in self.index['jobs']:
                    self._store_manifest(identity, self.index['jobs'][identity], response)
            else:
                return
            write(self.root / 'solver-public-index.json', self.index)
        if invalidated_job is not None:
            self._invalidate_active_refresh(invalidated_job)

    def installations(self):
        from tianix_solver_sdk.distribution import preprocessing_only, ReferenceClient, MISSING_ENVIRONMENT
        if preprocessing_only():
            descriptor = ReferenceClient().solvers()['solvers'][0]
            return [dict(id='mpm', adapter='mpm', label='前后处理版', version=descriptor['solver']['version'],
                         status='configured', bundled=False, availability=descriptor['availability'],
                         capabilities=dict(execution_available=False), message=MISSING_ENVIRONMENT)]
        try:
            descriptors = self.client(timeout=4.0).solvers()['solvers']
        except SolverIntegrationError as error:
            if error.code == 'SERVICE_UNAVAILABLE' and self._recover_upstream():
                descriptors = self.client(timeout=4.0).solvers()['solvers']
            else:
                if self._is_local_loopback_upstream() and self.discover_local_solver_entry() is None:
                    raise SolverIntegrationError(503, self.build_local_solver_not_installed_payload()) from error
                cuda_diag = self.diagnose_local_cuda()
                if self._is_local_loopback_upstream() and cuda_diag.get('error_code') == 'cuda_runtime_missing':
                    cuda_payload = build_cuda_runtime_missing_payload(cuda_diag, upstream_reason=str(error))
                    cached = self.index.get('descriptors') or []
                    if cached:
                        return [dict(id='mpm', solver_identity=d['solver'], adapter='mpm', label=d.get('display_name', 'MPM'),
                                     version=d['solver']['version'], build=d['solver']['build'],
                                     status='cuda_setup_required', bundled=True, protocol='tianix-solver-integration/1.0.0',
                                     capabilities=d,
                                     availability=dict(state='cuda_setup_required', error_code='cuda_runtime_missing',
                                                       code='CUDA_RUNTIME_MISSING', message=cuda_payload['message']),
                                     cuda_diagnosis=cuda_diag,
                                     message=cuda_payload['message']) for d in cached]
                    raise SolverIntegrationError(503, cuda_payload) from error
                cached = self.index.get('descriptors') or []
                if cached:
                    return [dict(id='mpm', solver_identity=d['solver'], adapter='mpm', label=d.get('display_name', 'MPM'),
                                 version=d['solver']['version'], build=d['solver']['build'],
                                 status='unavailable', bundled=True, protocol='tianix-solver-integration/1.0.0',
                                 capabilities=d, availability=dict(state='unavailable', message=str(error)),
                                 message='本地公共求解服务暂时不可达，正在尝试重连（已保留缓存能力描述）。') for d in cached]
                raise
        self.observe('GET', '/solver/v1/solvers', {}, {'solvers': descriptors})
        return [dict(id='mpm', solver_identity=descriptor['solver'], adapter='mpm', label=descriptor.get('display_name', 'MPM'),
                     version=descriptor['solver']['version'], build=descriptor['solver']['build'],
                     status='configured', bundled=True, protocol='tianix-solver-integration/1.0.0',
                     capabilities=descriptor, availability=descriptor.get('availability'),
                     message='公共服务已配置；能力发现不执行 CUDA 设备诊断。') for descriptor in descriptors]

    def _record(self, identity, workspace=''):
        with self.lock:
            record = self.index['jobs'].get(identity)
            if record is None:
                raise KeyError('当前服务中找不到该公共作业。')
            if workspace and record['workspace_id'] != workspace:
                raise SolverIntegrationError(403, dict(code='WORKSPACE_MISMATCH', message='作业不属于当前工作区。', retryable=False))
            return dict(record)

    @staticmethod
    def _missing(record, error):
        """The authoritative service no longer owns this job, so it cannot be running.

        The local observation stays unchanged on disk; a later successful
        response for the same ID still replaces this presentation.
        """
        response = record['response']
        progress = dict(response.get('progress') or {},
                        message='计算服务中已不存在该作业，按中断处理；保留最后一次观测记录。')
        return dict(record, response=dict(response, status='interrupted', progress=progress),
                    upstream_missing=dict(code=error.code, message=str(error), http_status=error.status,
                                          last_known_status=response['status']))

    def _refresh(self, identity, workspace=''):
        record = self._record(identity, workspace)
        if record['response']['status'] not in TERMINAL_ALL:
            try:
                client = self.client(record['workspace_id'])
                job = client.job(identity)
            except SolverIntegrationError as error:
                if error.status == 404 and error.code == 'OBJECT_NOT_FOUND':
                    return self._missing(record, error)
                raise
            self.observe('GET', '/solver/v1/jobs/' + identity, {}, job, workspace=record['workspace_id'])
            record = self._record(identity, workspace)
        return record

    def _managed(self, identity, record):
        from tianix_solver_sdk.error_sanitize import (
            sanitize_public_error_payload,
            sanitize_public_error_text,
        )

        job = sanitize_public_error_payload(record['response'])
        # Local paths belong to the desktop workspace, never to the upstream job.
        job.pop('input_path', None)
        job.pop('source_path', None)
        workspace = self.index['workspaces'].get(record['workspace_id'], {})
        path = workspace.get('local_directory') if isinstance(workspace, dict) else (workspace if isinstance(workspace, str) else None)
        status = 'completed' if job['status'] == 'succeeded' else job['status']
        can_retry = job['status'] in TERMINAL_ALL and bool(
            job.get('validation_id') or self._find_job_snapshot_dir(identity, record.get('workspace_id', ''))
        )
        raw_prog = job.get('progress') if isinstance(job.get('progress'), dict) else {}
        diag = _normalize_progress_diagnostics(job, status)
        progress_val = raw_prog.get('fraction')
        progress_phase = raw_prog.get('phase')
        raw_msg = sanitize_public_error_text(str(raw_prog.get('message') or ''))

        is_equilibrating = False
        if status == 'running':
            if isinstance(diag, dict) and diag.get('native_stage') == 'equilibrating':
                is_equilibrating = True
            elif progress_phase == 'equilibrating':
                is_equilibrating = True

        if is_equilibrating:
            progress_phase = 'equilibrating'
            progress_val = diag.get('equilibrium_fraction') if isinstance(diag, dict) else None
            msg_parts = ['初始地应力平衡中']
            if isinstance(diag, dict):
                eq_step = diag.get('equilibrium_step')
                if isinstance(eq_step, int):
                    msg_parts.append(f'第 {eq_step} 步')
                eq_t = diag.get('equilibrium_time_s')
                eq_end = diag.get('equilibrium_end_s')
                if isinstance(eq_t, float) and isinstance(eq_end, float) and eq_end > 0.0:
                    pct = (float(progress_val) * 100.0) if isinstance(progress_val, (int, float)) else 0.0
                    msg_parts.append(f'{eq_t:.4g} / {eq_end:.4g} s ({pct:.1f}%)')
                elif isinstance(eq_t, float):
                    msg_parts.append(f't = {eq_t:.4g} s')
                max_rms = diag.get('equilibrium_max_rms_speed_m_s')
                if isinstance(max_rms, float):
                    msg_parts.append(f'最大 RMS 速度 {max_rms:.3e} m/s')
            raw_msg = ' · '.join(msg_parts)

        upstream_missing = record.get('upstream_missing')
        if isinstance(upstream_missing, dict):
            upstream_missing = sanitize_public_error_payload(upstream_missing, _in_error_context=True)

        validation = self.index.get('validations', {}).get(job.get('validation_id')) or {}
        extras = {}
        if validation.get('workspace_id') == record['workspace_id']:
            estimate = (validation.get('response') or {}).get('estimate')
            if isinstance(estimate, dict) and 'estimate' not in job:
                extras['estimate'] = sanitize_public_error_payload(estimate)
        return dict(job, status=status, protocol_status=job['status'], public_job=job, **extras,
            title=record['title'], progress=progress_val,
            progress_phase=progress_phase,
            progress_diagnostics=diag,
            started_at=job.get('started_at'),
            finished_at=job.get('completed_at'),
            solver_name=(
                '统一隐式流固耦合 MPM' if job['solver'].get('id') == 'mpm.unified.implicit'
                else ('隐式固体 MPM' if job['solver'].get('id') == 'mpm.implicit.solid' else 'MPM')
            ) + ' ' + job['solver']['version'], solver_version=job['solver']['version'],
            workspace_path=path, result_path=str(Path(path) / 'results' / identity) if path else None,
            results_available=bool(job.get('result_revision') or record.get('manifest_summary', {}).get('has_datasets')),
            can_open_results=job['status'] not in {'queued', 'preparing'},
            archived=bool(record.get('archived')),
            parent_job_id=record.get('parent_job_id'),
            available_actions=['metadata'] + (
                (['pause', 'cancel'] if job['status'] == 'running'
                 else (['resume', 'cancel'] if job['status'] == 'paused'
                       else (['cancel'] if job['status'] in ACTIVE - {'cancel_requested'} else [])))
                if not upstream_missing else []
            ) + (['retry'] if can_retry else []),
            message=raw_msg, backend='mpm',
            protocol='tianix-solver-integration/1.0.0',
            **({'upstream_missing': upstream_missing} if upstream_missing else {}))

    def _cached_legacy_jobs(self) -> list[dict]:
        self._ensure_runtime_caches()
        legacy_obj = getattr(self, 'legacy', None)
        if legacy_obj is None:
            return []
        legacy_dir = getattr(legacy_obj, 'directory', None)
        sig: tuple[int, int] | None = None
        if isinstance(legacy_dir, Path):
            state_file = legacy_dir / 'state.json'
            try:
                st = state_file.stat()
                sig = (int(st.st_mtime_ns), int(st.st_size))
            except OSError:
                sig = (-1, -1)
        if sig is not None:
            with self.lock:
                cached = self._legacy_jobs_cache
                if cached is not None and cached[0] == sig:
                    return list(cached[1])
        try:
            items = list(legacy_obj.jobs())
        except (OSError, ValueError, KeyError, TypeError):
            items = []
        if sig is not None:
            with self.lock:
                self._legacy_jobs_cache = (sig, items)
        return list(items)

    def _refresh_active_jobs_coalesced(
        self, active_ids: list[str]
    ) -> dict[str, tuple[dict, SolverIntegrationError | None]]:
        self._ensure_runtime_caches()
        if not active_ids:
            return {}
        now_m = time.monotonic()
        disc_sig = self._endpoint_discovery_signature()
        wait_event: threading.Event | None = None
        own_flight: threading.Event | None = None
        with self._active_refresh_lock:
            cache_valid = False
            if (
                (now_m - self._active_refresh_at) < ACTIVE_REFRESH_TTL_S
                and disc_sig == self._active_refresh_discovery_sig
                and all(ident in self._active_refresh_records for ident in active_ids)
            ):
                has_transitional = False
                for ident in active_ids:
                    rec_cached, err_cached = self._active_refresh_records[ident]
                    if err_cached is None:
                        st_cached = (rec_cached.get('response') or {}).get('status')
                        if st_cached in {'cancel_requested', 'pause_requested'}:
                            has_transitional = True
                            break
                if not has_transitional:
                    cache_valid = True
            if cache_valid:
                return {ident: self._active_refresh_records[ident] for ident in active_ids}
            if self._active_refresh_inflight is not None:
                wait_event = self._active_refresh_inflight
            else:
                own_flight = threading.Event()
                self._active_refresh_inflight = own_flight

        if wait_event is not None:
            wait_event.wait(timeout=10.0)
            with self._active_refresh_lock:
                out_waited: dict[str, tuple[dict, SolverIntegrationError | None]] = {}
                for ident in active_ids:
                    if ident in self._active_refresh_records:
                        out_waited[ident] = self._active_refresh_records[ident]
                    else:
                        out_waited[ident] = (self._record(ident), None)
                return out_waited

        assert own_flight is not None
        circuit_error: SolverIntegrationError | None = None
        recovery_attempted = False
        circuit_lock = threading.Lock()

        def refresh_one(identity: str) -> tuple[str, dict, SolverIntegrationError | None]:
            nonlocal circuit_error, recovery_attempted
            rec_snapshot = self._record(identity)
            if rec_snapshot['response']['status'] in TERMINAL_ALL:
                return (identity, rec_snapshot, None)
            with circuit_lock:
                cached_err = circuit_error
            if cached_err is not None:
                return (identity, rec_snapshot, cached_err)
            tls = getattr(self, '_tls', None)
            if tls is not None:
                tls.fast_list = True
            try:
                return (identity, self._refresh(identity), None)
            except SolverIntegrationError as error:
                if error.code == 'SERVICE_UNAVAILABLE':
                    should_try_recover = False
                    with circuit_lock:
                        if not recovery_attempted:
                            recovery_attempted = True
                            should_try_recover = True
                    if should_try_recover and self._recover_upstream():
                        try:
                            return (identity, self._refresh(identity), None)
                        except SolverIntegrationError as retry_err:
                            error = retry_err
                    if error.code == 'SERVICE_UNAVAILABLE':
                        with circuit_lock:
                            circuit_error = error
                return (identity, self._record(identity), error)
            finally:
                if tls is not None:
                    tls.fast_list = False

        refreshed_map: dict[str, tuple[dict, SolverIntegrationError | None]] = {}
        try:
            first_id = active_ids[0]
            _, first_rec, first_err = refresh_one(first_id)
            refreshed_map[first_id] = (first_rec, first_err)
            rest_ids = active_ids[1:]
            if rest_ids:
                with ThreadPoolExecutor(max_workers=4) as pool:
                    for ident, rec_out, err_out in pool.map(refresh_one, rest_ids):
                        refreshed_map[ident] = (rec_out, err_out)
            post_sig = self._endpoint_discovery_signature()
            with self._active_refresh_lock:
                # A command may have won while the coalesced GET was in flight.
                with self.lock:
                    for ident, (record, _) in list(refreshed_map.items()):
                        latest = self.index['jobs'].get(ident)
                        if latest and latest.get('observed_at') != record.get('observed_at'):
                            refreshed_map[ident] = (dict(latest), None)
                self._active_refresh_records.update(refreshed_map)
                self._active_refresh_at = time.monotonic()
                self._active_refresh_discovery_sig = post_sig
            return refreshed_map
        finally:
            with self._active_refresh_lock:
                if self._active_refresh_inflight is own_flight:
                    self._active_refresh_inflight = None
            own_flight.set()

    def jobs(self, query):
        self._ensure_runtime_caches()
        value = lambda key, default='': query.get(key, [default])[0]
        sort = value('sort', 'created_at')
        if sort not in ('created_at', 'finished_at'):
            raise ValueError('排序字段无效。')
        offset = max(0, int(value('offset', '0')))
        limit = max(1, min(100, int(value('limit', '30'))))
        status_filter = value('status')
        ws_prefix = value('workspace_prefix')
        project_filter = value('project_id')
        solver_filter = value('solver')
        archived_filter = value('archived')
        q_fold = str(value('q')).casefold()
        lower, upper = date_interval(value('since'), value('until'))

        with self.lock:
            jobs_snapshot = {ident: dict(rec) for ident, rec in self.index['jobs'].items() if isinstance(rec, dict)}
            workspaces_snapshot = dict(self.index.get('workspaces') or {})
            legacy_meta_snapshot = dict(self.index.get('legacy_metadata') or {})

        active_candidates = [
            ident
            for ident, rec in jobs_snapshot.items()
            if (rec.get('response') or {}).get('status') not in TERMINAL_ALL
        ]
        refreshed_active: dict[str, tuple[dict, SolverIntegrationError | None]] = {}
        if active_candidates:
            if status_filter == 'terminal':
                # Zero-network fast path for historical/terminal list queries.
                with self._active_refresh_lock:
                    for ident in active_candidates:
                        if ident in self._active_refresh_records:
                            refreshed_active[ident] = self._active_refresh_records[ident]
            else:
                refreshed_active = self._refresh_active_jobs_coalesced(active_candidates)

        # Build lightweight index entries first so filtering, sorting & pagination happen
        # before per-row _managed() / _find_job_snapshot_dir() assembly.
        light_entries: list[dict] = []
        for ident, base_rec in jobs_snapshot.items():
            rec = base_rec
            err: SolverIntegrationError | None = None
            if ident in refreshed_active:
                rec, err = refreshed_active[ident]
            resp = rec.get('response') or {}
            raw_status = resp.get('status', 'unknown')
            if err is not None:
                eff_status = 'unknown'
            elif raw_status == 'succeeded':
                eff_status = 'completed'
            else:
                eff_status = raw_status
            ws_id = rec.get('workspace_id', '')
            ws_entry = workspaces_snapshot.get(ws_id, {})
            if isinstance(ws_entry, dict):
                ws_path = ws_entry.get('local_directory')
            elif isinstance(ws_entry, str):
                ws_path = ws_entry
            else:
                ws_path = None
            solver_doc = resp.get('solver') if isinstance(resp.get('solver'), dict) else {}
            light_entries.append(dict(
                kind='public',
                job_id=ident,
                record=rec,
                error=err,
                status=eff_status,
                workspace_id=ws_id,
                workspace_path=ws_path,
                project_id=rec.get('project_id') or '',
                solver_id=solver_doc.get('id') or 'mpm',
                archived=bool(rec.get('archived')),
                title=str(rec.get('title') or ''),
                created_at=resp.get('created_at'),
                finished_at=resp.get('completed_at'),
            ))

        for ljob in self._cached_legacy_jobs():
            if not isinstance(ljob, dict) or 'job_id' not in ljob:
                continue
            lid = ljob['job_id']
            lmeta = legacy_meta_snapshot.get(lid) if isinstance(legacy_meta_snapshot.get(lid), dict) else {}
            ltitle = lmeta.get('title') if 'title' in lmeta else ljob.get('title', '')
            larch = lmeta.get('archived') if 'archived' in lmeta else ljob.get('archived', False)
            light_entries.append(dict(
                kind='legacy',
                job_id=lid,
                legacy_job=ljob,
                status=ljob.get('status', 'unknown'),
                workspace_id=ljob.get('workspace_id', ''),
                workspace_path=ljob.get('workspace_path'),
                project_id=ljob.get('project_id') or '',
                solver_id='legacy',
                archived=bool(larch),
                title=str(ltitle or ''),
                created_at=ljob.get('created_at'),
                finished_at=ljob.get('finished_at'),
            ))

        active_count = sum(1 for item in light_entries if item['status'] in ACTIVE)
        unknown_count = sum(1 for item in light_entries if item['status'] == 'unknown')

        filtered: list[dict] = []
        for item in light_entries:
            if status_filter:
                j_status = item['status']
                if status_filter == 'active':
                    matched = j_status in ACTIVE or j_status == 'unknown'
                elif status_filter == 'terminal':
                    matched = j_status not in ACTIVE and j_status != 'unknown'
                else:
                    matched = j_status == status_filter
                if not matched:
                    continue
            if ws_prefix:
                wpath = item['workspace_path']
                if not wpath or not _safe_is_relative_to(wpath, ws_prefix):
                    continue
            if project_filter:
                if item['project_id'] != project_filter and item['workspace_id'] != project_filter:
                    continue
            if solver_filter:
                if solver_filter not in (item['solver_id'], 'mpm'):
                    continue
            if archived_filter != 'all':
                want_archived = archived_filter == 'true'
                if bool(item['archived']) != want_archived:
                    continue
            if q_fold and q_fold not in item['title'].casefold():
                continue
            if not (lower <= timestamp(item['created_at']) <= upper):
                continue
            filtered.append(item)

        filtered.sort(key=lambda item: (timestamp(item.get(sort)), item['job_id']), reverse=True)
        page_slice = filtered[offset:offset + limit]

        page_jobs: list[dict] = []
        for item in page_slice:
            if item['kind'] == 'legacy':
                try:
                    page_jobs.append(self._legacy_managed(item['legacy_job']))
                except (OSError, ValueError, KeyError, TypeError):
                    continue
            else:
                managed = self._managed(item['job_id'], item['record'])
                err = item['error']
                if err is not None:
                    managed = dict(
                        managed,
                        last_known_status=managed['status'],
                        status='unknown',
                        refresh_error=dict(
                            code=err.code,
                            message=str(err),
                            http_status=err.status,
                            retryable=err.retryable,
                        ),
                    )
                page_jobs.append(managed)

        return dict(
            jobs=page_jobs,
            total=len(filtered),
            active_count=active_count,
            complete=not unknown_count,
            unknown_count=unknown_count,
        )

    def _ensure_input_summary(self, identity: str, record: dict, job: dict | None = None, workspace: str = '') -> tuple[dict | None, dict]:
        resp_doc = record.get('response') if isinstance(record.get('response'), dict) else {}
        val_id = resp_doc.get('validation_id')
        validations_map = self.index.get('validations') or {}
        val_entry = validations_map.get(val_id) if val_id else None
        validation = (val_entry.get('response') or {}) if isinstance(val_entry, dict) else {}
        if val_entry and (not isinstance(val_entry, dict) or not isinstance(validation, dict)
                          or val_entry.get('workspace_id') != record['workspace_id']
                          or validation.get('workspace_id', record['workspace_id']) != record['workspace_id']
                          or validation.get('validation_id') != val_id
                          or validation.get('input_digest', resp_doc.get('input_digest')) != resp_doc.get('input_digest')):
            return None, {}
        summary = record.get('input_summary')
        if summary is None and validation.get('effective_parameters'):
            try:
                parameters = self.client(record['workspace_id']).artifact_json(validation['effective_parameters'])['parameters']
                grid = parameters.get('grid', {})
                summary = dict(
                    rigid_contact_bodies=sum(
                        body.get('type') == 'rigid' for body in parameters.get('contact', {}).get('bodies', [])
                    ),
                    source=validation['effective_parameters'],
                )
                counts = [grid.get('n' + axis) for axis in 'xyz']
                solver_id = ((resp_doc.get('solver') or {}).get('id')) or (
                    (((job or {}).get('public_job') or {}).get('solver') or {}).get('id')
                )
                solid_case = solver_id in {'mpm.implicit.solid', 'mpm.unified.implicit'}

                def _attach_fluid_ports(comp_dom: dict, bbox_2x3: list, axes_map: dict, oct_lvl: int = 0) -> dict:
                    comp_dom.setdefault('bounds_m', [*bbox_2x3[0], *bbox_2x3[1]])
                    comp_dom.setdefault('boundary_ports', [])
                    comp_dom.setdefault('outlet_planes', [])
                    try:
                        from particraft_preprocessing.boundary_ports import (
                            build_boundary_ports_preview,
                            classify_boundary_ports,
                        )
                        dom_flat = [*bbox_2x3[0], *bbox_2x3[1]]
                        r_dx = [
                            (float(axes_map[a][-1]) - float(axes_map[a][0])) / max(len(axes_map[a]) - 1, 1)
                            for a in 'xyz'
                        ]
                        f_dx = [d / float(1 << max(oct_lvl, 0)) for d in r_dx]
                        ports_list = build_boundary_ports_preview(
                            parameters, dom_flat, root_cell_size_m=r_dx, finest_cell_size_m=f_dx, max_level=oct_lvl
                        )
                        cls_ports = classify_boundary_ports(parameters, dom_flat)
                        comp_dom['outlet_planes'] = cls_ports['full_outlet_planes']
                        if ports_list:
                            comp_dom['boundary_ports'] = ports_list
                    except Exception:
                        pass
                    return comp_dom

                if solid_case:
                    summary['rigid_contact_bodies'] = len(parameters.get('rigids', []))
                    g_kind_raw = str(grid.get('kind') or 'uniform').strip().lower()
                    g_kind = 'orthogonal' if g_kind_raw == 'rectilinear' else g_kind_raw
                    axes_spec = grid.get('axes_m') if isinstance(grid.get('axes_m'), dict) else None
                    if g_kind == 'orthogonal' and axes_spec and all(isinstance(axes_spec.get(a), list) and len(axes_spec[a]) >= 2 for a in 'xyz'):
                        axes_clean = {a: [float(v) for v in axes_spec[a]] for a in 'xyz'}
                        counts_ortho = [len(axes_clean[a]) - 1 for a in 'xyz']
                        cell_total = math.prod(counts_ortho)
                        bbox = [[axes_clean[a][0] for a in 'xyz'], [axes_clean[a][-1] for a in 'xyz']]
                        summary['grid'] = dict(kind='orthogonal', cells=counts_ortho, cell_count=cell_total, units='m')
                        summary['computational_domain'] = _attach_fluid_ports(dict(
                            solver='mpm',
                            source='input',
                            units='m',
                            bounding_box=bbox,
                            bounds_m=[*bbox[0], *bbox[1]],
                            fixed_planes=[],
                            outlet_planes=[],
                            boundary_ports=[],
                            grid=dict(kind='orthogonal', cells=counts_ortho, cell_count=cell_total, axes_m=axes_clean),
                        ), bbox, axes_clean, 0)
                        counts = []
                    elif g_kind == 'octree':
                        if axes_spec and all(isinstance(axes_spec.get(a), list) and len(axes_spec[a]) >= 2 for a in 'xyz'):
                            axes_clean = {a: [float(v) for v in axes_spec[a]] for a in 'xyz'}
                            root_counts = [len(axes_clean[a]) - 1 for a in 'xyz']
                            bbox = [[axes_clean[a][0] for a in 'xyz'], [axes_clean[a][-1] for a in 'xyz']]
                        else:
                            root_counts = [int(v) for v in grid.get('cells', [])]
                            origin_oct = [float(v) for v in grid.get('origin_m', [0.0, 0.0, 0.0])]
                            lengths_oct = [float(v) for v in grid.get('lengths_m', [])]
                            if len(root_counts) == 3 and len(origin_oct) == 3 and len(lengths_oct) == 3:
                                axes_clean = {
                                    a: [origin_oct[i] + lengths_oct[i] * k / root_counts[i] for k in range(root_counts[i] + 1)]
                                    for i, a in enumerate('xyz')
                                }
                                bbox = [origin_oct, [origin_oct[i] + lengths_oct[i] for i in range(3)]]
                            else:
                                axes_clean = None
                                bbox = None
                        if axes_clean is not None and bbox is not None:
                            cell_total = math.prod(root_counts)
                            oct_max_lvl = int(grid.get('max_level', 1))
                            oct_grid_doc: dict = dict(
                                kind='octree',
                                cells=root_counts,
                                cell_count=cell_total,
                                leaf_count=cell_total,
                                max_level=oct_max_lvl,
                                axes_m=axes_clean,
                            )
                            try:
                                from particraft_preprocessing.octree_preview import (
                                    build_octree_from_unified_spec,
                                )
                                ws_dir = (job or {}).get('workspace') or record.get('workspace') or workspace
                                root_dir_arg = Path(ws_dir) if (ws_dir and Path(ws_dir).is_dir()) else None
                                live_tree, _ = build_octree_from_unified_spec(
                                    grid,
                                    parameters,
                                    root_dir=root_dir_arg,
                                )
                                cell_total = int(live_tree.nleaf)
                                oct_grid_doc['cell_count'] = cell_total
                                oct_grid_doc['leaf_count'] = cell_total
                                oct_grid_doc['topology_digest'] = _octree_topology_digest(
                                    live_tree.lower_m, live_tree.size_m
                                )
                            except Exception:
                                pass
                            summary['grid'] = dict(
                                kind='octree',
                                cells=root_counts,
                                cell_count=cell_total,
                                max_level=oct_max_lvl,
                                units='m',
                            )
                            summary['computational_domain'] = _attach_fluid_ports(dict(
                                solver='mpm',
                                source='input',
                                units='m',
                                bounding_box=bbox,
                                bounds_m=[*bbox[0], *bbox[1]],
                                fixed_planes=[],
                                outlet_planes=[],
                                boundary_ports=[],
                                grid=oct_grid_doc,
                            ), bbox, axes_clean, oct_max_lvl)
                        counts = []
                    else:
                        counts = grid.get('cells', []) if g_kind == 'uniform' else []
                if len(counts) == 3 and not grid.get('inp') and not grid.get('axes') and all(type(value) is int and value > 0 for value in counts):
                    cell_total = math.prod(counts)
                    summary['grid'] = dict(cells=counts, cell_count=cell_total, units='m')
                    if solid_case and 'origin_m' in grid:
                        origin = grid.get('origin_m')
                    else:
                        origin = grid.get('origin', [0., 0., 0.])
                    lengths = grid.get('lengths_m', []) if solid_case else [grid.get('L' + axis) for axis in 'xyz']
                    if len(origin) == len(lengths) == 3 and all(isinstance(value, (int, float)) and math.isfinite(value) for value in [*origin, *lengths]):
                        axes_uniform = {
                            axis: [float(origin[i]) + float(lengths[i]) * k / counts[i] for k in range(counts[i] + 1)]
                            for i, axis in enumerate('xyz')
                        }
                        bbox_u = [[float(origin[i]) for i in range(3)], [float(origin[i]) + float(lengths[i]) for i in range(3)]]
                        comp_u = dict(
                            solver='mpm',
                            source='input',
                            units='m',
                            bounding_box=bbox_u,
                            bounds_m=[*bbox_u[0], *bbox_u[1]],
                            fixed_planes=[],
                            outlet_planes=[],
                            boundary_ports=[],
                            grid=dict(kind='uniform', cells=list(counts), cell_count=cell_total, axes_m=axes_uniform),
                        )
                        if solid_case:
                            summary['computational_domain'] = _attach_fluid_ports(comp_u, bbox_u, axes_uniform, 0)
                        else:
                            summary['computational_domain'] = comp_u
                with self.lock:
                    if identity in self.index['jobs']:
                        _strip_inline_edges_from_summary(summary)
                        self.index['jobs'][identity]['input_summary'] = summary
                        write(self.root / 'solver-public-index.json', self.index)
            except (SolverIntegrationError, OSError, ValueError, KeyError, TypeError):
                summary = None  # Missing history never substitutes guessed dimensions.
        elif _strip_inline_edges_from_summary(summary):
            with self.lock:
                if identity in self.index['jobs']:
                    self.index['jobs'][identity]['input_summary'] = summary
                    write(self.root / 'solver-public-index.json', self.index)
        return summary, validation

    def _verified_input_path(self, identity, owner, job, validation):
        """Reuse the project receipt saved by Studio at validation, without fetching or repairing it."""
        from tianix_solver_sdk.workspace import read_json_resilient

        ref = validation.get('resolved_input')
        digest = job.get('input_digest')
        val_id = job.get('validation_id')
        workspace = self.index['workspaces'].get(owner)
        if (not owner or job.get('workspace_id') != owner or job.get('job_id') != identity
                or not isinstance(workspace, dict) or workspace.get('workspace_id') != owner
                or workspace.get('local_directory') != job.get('workspace_path')
                or not val_id or validation.get('status') != 'valid'
                or not isinstance(ref, dict) or not ref.get('artifact_id')
                or not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest)
                or ref.get('sha256') != digest or validation.get('input_digest') != digest):
            return None
        try:
            root = Path(job['workspace_path'])
            if not root.is_absolute() or root.resolve(strict=True) != root:
                return None
            receipt = root / '.solver-integration' / 'state.json'
            if receipt.resolve(strict=True) != receipt or not receipt.is_file():
                return None
            state = read_json_resilient(receipt, strict=True)
            if state['workspace_id'] != owner or state['jobs'][identity]['validation_id'] != val_id:
                return None
            entry = state['validations'][val_id]
            frozen = entry['frozen_input']
            if (frozen['validation_id'] != val_id or frozen['input_digest'] != digest
                    or frozen['resolved_input'] != ref):
                return None
            target = root / entry['resolved_input_path']
            if (not target.is_relative_to(root) or '..' in target.parts or target.suffix.lower() != '.json'
                    or target.resolve(strict=True) != target or not target.is_file()):
                return None
            with target.open('rb') as stream:
                if hashlib.file_digest(stream, 'sha256').hexdigest() == digest:
                    return str(target)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError):
            # A missing, relocated or edited snapshot must not break the rest of the detail view.
            return None
        return None

    def detail(self, identity, workspace=''):
        if self.legacy.has(identity):
            return self._legacy_managed(self.legacy.detail(identity), workspace)
        record = self._refresh(identity, workspace)
        job = self._managed(identity, record)
        resp_doc = record.get('response') if isinstance(record.get('response'), dict) else {}
        summary, validation = self._ensure_input_summary(identity, record, job=job, workspace=workspace)
        path = self._verified_input_path(identity, record['workspace_id'], job, validation)
        if path:
            job['input_path'] = path
        return dict(job, input_summary=summary, effective_parameters=validation.get('effective_parameters'),
                    resolved_input=validation.get('resolved_input'), input_digest=resp_doc.get('input_digest'))

    def _command(self, identity, command_name, workspace='', legacy_msg='旧版作业仅保留历史记录，不支持该操作。'):
        if self.legacy.has(identity):
            self._legacy_managed(self.legacy.detail(identity), workspace)
            raise ValueError(legacy_msg)
        # Authorize locally. The authoritative command returns the current Job even
        # when publication has already won; a blocking GET must not delay cancellation.
        record = self._record(identity, workspace)
        try:
            response = self.client(record['workspace_id']).command(identity, command_name)
        except SolverIntegrationError as error:
            if error.status == 404 and error.code == 'OBJECT_NOT_FOUND':
                return self._managed(identity, self._missing(record, error))
            raise
        self.observe('POST', '/solver/v1/jobs/' + identity + '/commands', {}, response, workspace=record['workspace_id'])
        return self._managed(identity, self._record(identity))

    def pause(self, identity, workspace=''):
        return self._command(identity, 'pause', workspace, '旧版作业仅保留历史记录，不能由当前服务暂停。')

    def resume(self, identity, workspace=''):
        return self._command(identity, 'resume', workspace, '旧版作业仅保留历史记录，不能由当前服务恢复。')

    def cancel(self, identity, workspace=''):
        return self._command(identity, 'cancel', workspace, '旧版作业仅保留历史记录，不能由当前服务取消。')

    def _legacy_managed(self, job, workspace=''):
        if workspace and job.get('workspace_id') != workspace:
            raise SolverIntegrationError(403, dict(code='WORKSPACE_MISMATCH', message='作业不属于当前工作区。', retryable=False))
        with self.lock:
            metadata = self.index.get('legacy_metadata', {}).get(job['job_id'], {})
            return dict(job, **metadata, available_actions=['metadata'])

    def _candidate_service_roots_for_job(self, workspace_id: str) -> list[Path]:
        roots = list(self._candidate_solver_state_dirs())
        ws_info = self.index.get('workspaces', {}).get(workspace_id) or {}
        local_dir = ws_info.get('local_directory') if isinstance(ws_info, dict) else (ws_info if isinstance(ws_info, str) else None)
        if isinstance(local_dir, str) and local_dir.strip():
            base = Path(local_dir)
            for ancestor in (base, base.parent, base.parent.parent):
                roots.append(ancestor / '.solver-service')
        seen: set[str] = set()
        ordered: list[Path] = []
        for r in roots:
            k = os.path.normcase(str(r))
            if k not in seen:
                seen.add(k)
                ordered.append(r)
        return ordered

    def _list_workspace_subdirs_cached(self, ws_parent: Path) -> tuple[Path, ...]:
        self._ensure_runtime_caches()
        cache_key = os.path.normcase(str(ws_parent))
        now_m = time.monotonic()
        with self.lock:
            cached = self._ws_subdirs_cache.get(cache_key)
            if cached is not None and (now_m - cached[0]) < SNAPSHOT_DIR_CACHE_TTL_S:
                return cached[1]
        subdirs: list[Path] = []
        if ws_parent.is_dir():
            try:
                for sub in ws_parent.iterdir():
                    if sub.is_dir():
                        subdirs.append(sub)
            except OSError:
                pass
        result = tuple(subdirs)
        with self.lock:
            self._ws_subdirs_cache[cache_key] = (now_m, result)
            if len(self._ws_subdirs_cache) > 64:
                self._ws_subdirs_cache.pop(next(iter(self._ws_subdirs_cache)), None)
        return result

    def _find_job_snapshot_dir(self, identity: str, workspace_id: str, validation_id: str | None = None) -> Path | None:
        self._ensure_runtime_caches()
        cache_key = (identity, workspace_id or '', validation_id or '')
        now_m = time.monotonic()
        with self.lock:
            cached = self._snapshot_dir_cache.get(cache_key)
            if cached is not None and (now_m - cached[0]) < SNAPSHOT_DIR_CACHE_TTL_S:
                found_cached = cached[1]
                if found_cached is None or (found_cached / 'case.yaml').is_file():
                    return found_cached
        raw_id = identity[4:] if identity.startswith('job-') else identity
        job_names = [identity]
        if raw_id != identity:
            job_names.append(raw_id)
        found: Path | None = None
        for root_dir in self._candidate_service_roots_for_job(workspace_id):
            if not root_dir.is_dir():
                continue
            ws_candidates: list[Path] = []
            if workspace_id:
                ws_candidates.append(root_dir / 'workspaces' / workspace_id)
            ws_parent = root_dir / 'workspaces'
            for sub in self._list_workspace_subdirs_cached(ws_parent):
                if sub not in ws_candidates:
                    ws_candidates.append(sub)
            for ws_dir in ws_candidates:
                for jname in job_names:
                    inp = ws_dir / 'jobs' / jname / 'input'
                    if (inp / 'case.yaml').is_file():
                        found = inp
                        break
                if found is not None:
                    break
                if validation_id:
                    vdir = ws_dir / 'validations' / validation_id
                    if (vdir / 'case.yaml').is_file():
                        found = vdir
                        break
            if found is not None:
                break
        with self.lock:
            self._snapshot_dir_cache[cache_key] = (now_m, found)
            if len(self._snapshot_dir_cache) > 1024:
                self._snapshot_dir_cache.pop(next(iter(self._snapshot_dir_cache)), None)
        return found

    def _register_recovery_workspace(self, workspace_id: str, fallback_title: str) -> tuple[SolverIntegrationClient, str]:
        ws_meta = self.index.get('workspaces', {}).get(workspace_id) or {}
        local_dir_raw = ws_meta.get('local_directory') if isinstance(ws_meta, dict) else (ws_meta if isinstance(ws_meta, str) else None)
        reg_dir = Path(local_dir_raw) if (isinstance(local_dir_raw, str) and local_dir_raw) else (self.root / 'recovered-workspaces' / (workspace_id or 'default'))
        try:
            reg_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            reg_dir = self.root / 'recovered-workspaces' / (workspace_id or 'default')
            reg_dir.mkdir(parents=True, exist_ok=True)
        base_client = self.client('')
        created = base_client.register_workspace(reg_dir, display_name=fallback_title or reg_dir.name)
        new_ws = created['workspace_id']
        self.observe('POST', '/solver/v1/workspaces', dict(display_name=fallback_title or reg_dir.name, local_directory=str(reg_dir)), created)
        return self.client(new_ws), new_ws

    @staticmethod
    def _workspace_missing(error: SolverIntegrationError) -> bool:
        # Legacy engines share OBJECT_NOT_FOUND with missing artifacts and assets.
        return error.code in ('WORKSPACE_NOT_FOUND', 'WORKSPACE_EXPIRED') or (
            error.status == 404 and error.code == 'OBJECT_NOT_FOUND'
            and str(error).casefold() in ('workspace not found', 'unknown workspace.')
        )

    def _ensure_upstream_workspace(self, workspace_id: str, fallback_title: str) -> tuple[SolverIntegrationClient, str]:
        if not workspace_id:
            return self._register_recovery_workspace(workspace_id, fallback_title)
        client = self.client(workspace_id)
        probe_id = '0' * 32
        try:
            client.artifact(probe_id)
            return client, workspace_id
        except SolverIntegrationError as exc:
            if not self._workspace_missing(exc):
                if exc.status == 404:
                    return client, workspace_id
                raise
        return self._register_recovery_workspace(workspace_id, fallback_title)

    def _reconstruct_document_from_snapshot_dir(self, client: SolverIntegrationClient, snap_dir: Path) -> dict | None:
        raw_case = _load_structured_case(snap_dir / 'case.yaml')
        if not isinstance(raw_case, dict):
            return None
        raw_assets_meta = read(snap_dir / 'assets.json', {})
        assets_meta: dict[str, dict] = {}
        predeclared_by_role: dict[str, tuple[Path, str | None]] = {}
        if isinstance(raw_assets_meta, dict):
            for k, v in raw_assets_meta.items():
                if isinstance(v, dict):
                    assets_meta[str(k)] = v
                    role_val = v.get('role')
                    cand_file = snap_dir / str(v.get('staged_file') or k)
                    if isinstance(role_val, str) and role_val and cand_file.is_file():
                        predeclared_by_role[role_val] = (cand_file, v.get('sha256'))
        elif isinstance(raw_assets_meta, list):
            for entry in raw_assets_meta:
                if isinstance(entry, dict):
                    fname = entry.get('staged_file') or entry.get('filename') or entry.get('name')
                    if isinstance(fname, str) and fname:
                        assets_meta[fname] = entry
                        role_val = entry.get('role')
                        cand_file = snap_dir / fname
                        if isinstance(role_val, str) and role_val and cand_file.is_file():
                            predeclared_by_role[role_val] = (cand_file, entry.get('sha256'))
        uploaded_by_file: dict[str, tuple[str, dict]] = {}
        doc_assets: list[dict] = []

        def rewrite(node, depth: int = 0):
            if isinstance(node, list):
                return [rewrite(el, depth + 1) for el in node]
            if not isinstance(node, dict):
                return node
            out = {}
            for k, v in node.items():
                if depth == 0 and k == 'extensions':
                    out[k] = deepcopy(v)
                    continue
                if k == 'output' and isinstance(v, dict) and 'dir' in v:
                    cleaned_out = {ok: ov for ok, ov in v.items() if ok != 'dir'}
                    out[k] = rewrite(cleaned_out, depth + 1)
                    continue
                if k in SNAPSHOT_ASSET_KEYS and isinstance(v, str):
                    ref_str = v.strip()
                    if ref_str.startswith('asset:'):
                        role_existing = ref_str[6:]
                        if not any(a['role'] == role_existing for a in doc_assets):
                            pre = predeclared_by_role.get(role_existing)
                            if pre is None:
                                raise FileNotFoundError(f'Missing snapshot asset role: {role_existing}')
                            cand_path, expected_sha = pre
                            if expected_sha and hashlib.sha256(cand_path.read_bytes()).hexdigest() != expected_sha:
                                raise ValueError(f'Snapshot asset digest mismatch: {cand_path.name}')
                            rec = client.upload_artifact(cand_path, name=cand_path.name, role=role_existing)
                            uploaded_by_file[str(cand_path.resolve())] = (role_existing, rec)
                            doc_assets.append(dict(role=role_existing, artifact_id=rec['artifact_id'], sha256=rec['sha256']))
                        out[k] = ref_str
                        continue
                    rel_clean = ref_str.replace('\\', '/').strip()
                    rel_posix = PurePosixPath(rel_clean)
                    if not rel_clean or ':' in rel_clean or rel_posix.is_absolute() or any(p in ('', '.', '..') for p in rel_posix.parts):
                        raise FileNotFoundError(f'Invalid snapshot asset reference: {ref_str}')
                    asset_file = (snap_dir / Path(*rel_posix.parts)).resolve()
                    if not asset_file.is_relative_to(snap_dir.resolve()) or not asset_file.is_file():
                        raise FileNotFoundError(f'Missing snapshot asset file: {ref_str}')
                    expected_sha = (assets_meta.get(rel_clean) or assets_meta.get(asset_file.name) or {}).get('sha256')
                    if expected_sha:
                        actual_sha = hashlib.sha256(asset_file.read_bytes()).hexdigest()
                        if actual_sha != expected_sha:
                            raise ValueError(f'Snapshot asset digest mismatch: {asset_file.name}')
                    file_key = str(asset_file)
                    if file_key not in uploaded_by_file:
                        role_name = f'snap_{len(uploaded_by_file):03d}_{re.sub(r"[^A-Za-z0-9_.-]", "_", asset_file.stem)[:24]}'
                        rec = client.upload_artifact(asset_file, name=asset_file.name, role=role_name)
                        uploaded_by_file[file_key] = (role_name, rec)
                        doc_assets.append(dict(role=role_name, artifact_id=rec['artifact_id'], sha256=rec['sha256']))
                    role_bound = uploaded_by_file[file_key][0]
                    out[k] = f'asset:{role_bound}'
                else:
                    out[k] = rewrite(v, depth + 1)
            return out

        try:
            rewritten_params = rewrite(raw_case)
        except (FileNotFoundError, ValueError, OSError):
            return None
        if not isinstance(rewritten_params, dict):
            return None
        return dict(parameters=rewritten_params, assets=doc_assets)

    def _reconstruct_document_from_validation(
        self,
        client: SolverIntegrationClient,
        identity: str,
        workspace_id: str,
        validation_id: str | None,
    ) -> dict | None:
        if not validation_id:
            return None
        val_entry = self.index.get('validations', {}).get(validation_id) or {}
        val_resp = val_entry.get('response') or {}
        if not val_resp:
            try:
                fetched_val = client.call('GET', f'/solver/v1/validations/{validation_id}')
                if isinstance(fetched_val, dict):
                    val_resp = fetched_val
            except SolverIntegrationError:
                val_resp = {}
        doc_candidate: dict | None = None
        bindings: list[dict] = []
        if isinstance(val_resp.get('resolved_input'), dict):
            try:
                frozen = client.artifact_json(val_resp['resolved_input'])
                if isinstance(frozen, dict):
                    if isinstance(frozen.get('document'), dict):
                        doc_candidate = deepcopy(frozen['document'])
                        bindings = list(frozen.get('asset_bindings') or [])
                    elif isinstance(frozen.get('parameters'), dict):
                        doc_candidate = dict(
                            parameters=deepcopy(frozen['parameters']),
                            assets=deepcopy(frozen.get('assets') or []),
                            assumptions=deepcopy(frozen.get('assumptions') or []),
                        )
                        bindings = list(frozen.get('asset_bindings') or [])
            except (SolverIntegrationError, ValueError, KeyError, TypeError):
                doc_candidate = None
        if doc_candidate is None and isinstance(val_entry.get('document'), dict):
            doc_candidate = deepcopy(val_entry['document'])
        if doc_candidate is None and isinstance(val_resp.get('effective_parameters'), dict):
            try:
                eff = client.artifact_json(val_resp['effective_parameters'])
                if isinstance(eff, dict) and isinstance(eff.get('parameters'), dict):
                    raw_bindings = list(eff.get('asset_bindings') or [])
                    bindings = raw_bindings
                    doc_candidate = dict(
                        parameters=deepcopy(eff['parameters']),
                        assets=[
                            dict(role=b['role'], artifact_id=b['artifact_id'], sha256=b['sha256'])
                            for b in raw_bindings
                            if isinstance(b, dict) and all(k in b for k in ('role', 'artifact_id', 'sha256'))
                        ],
                    )
            except (SolverIntegrationError, ValueError, KeyError, TypeError):
                doc_candidate = None
        if not isinstance(doc_candidate, dict) or not isinstance(doc_candidate.get('parameters'), dict):
            return None
        raw_assets = doc_candidate.get('assets')
        if not isinstance(raw_assets, list):
            raw_assets = []
        snap_dir = self._find_job_snapshot_dir(identity, workspace_id, validation_id)
        binding_by_role = {b.get('role'): b for b in bindings if isinstance(b, dict) and b.get('role')}
        verified_assets: list[dict] = []
        for item in raw_assets:
            if not isinstance(item, dict) or not all(k in item for k in ('role', 'artifact_id', 'sha256')):
                return None
            role = str(item['role'])
            art_id = str(item['artifact_id'])
            sha = str(item['sha256'])
            available = False
            try:
                meta = client.artifact(art_id)
                available = isinstance(meta, dict) and meta.get('sha256') == sha
            except SolverIntegrationError:
                available = False
            if available:
                verified_assets.append(dict(role=role, artifact_id=art_id, sha256=sha))
                continue
            if snap_dir is None:
                return None
            re_uploaded = None
            native_name = (binding_by_role.get(role) or {}).get('native_name')
            candidates: list[Path] = []
            if isinstance(native_name, str) and native_name:
                candidates.append(snap_dir / Path(native_name).name)
            try:
                for p in sorted(snap_dir.iterdir()):
                    if p.is_file() and p not in candidates:
                        candidates.append(p)
            except OSError:
                pass
            for cand in candidates:
                try:
                    if cand.is_file() and hashlib.sha256(cand.read_bytes()).hexdigest() == sha:
                        re_uploaded = client.upload_artifact(cand, name=cand.name, role=role)
                        break
                except (OSError, ValueError):
                    continue
            if re_uploaded is None:
                return None
            verified_assets.append(dict(role=role, artifact_id=re_uploaded['artifact_id'], sha256=re_uploaded['sha256']))
        clean_doc = dict(parameters=doc_candidate['parameters'], assets=verified_assets)
        if isinstance(doc_candidate.get('assumptions'), list) and doc_candidate['assumptions']:
            clean_doc['assumptions'] = [str(x) for x in doc_candidate['assumptions'] if str(x).strip()]
        return clean_doc

    def _revalidate_from_snapshot(self, identity: str, record: dict) -> tuple[str, str] | None:
        job = record['response']
        workspace_id = record['workspace_id']
        validation_id = job.get('validation_id')
        try:
            descriptors = self.client().solvers().get('solvers') or []
        except SolverIntegrationError as err:
            if err.code == 'SERVICE_UNAVAILABLE' and self._recover_upstream():
                descriptors = self.client().solvers().get('solvers') or []
            else:
                return None
        if not descriptors:
            return None
        orig_solver_id = (job.get('solver') or {}).get('id')
        descriptor = next(
            (d for d in descriptors if (d.get('solver') or {}).get('id') == orig_solver_id and d.get('input_profiles')),
            None,
        )
        if descriptor is None:
            descriptor = next((d for d in descriptors if d.get('input_profiles')), None)
        if descriptor is None:
            return None
        profiles = descriptor.get('input_profiles') or []
        if not profiles:
            return None
        prof = profiles[0]
        schema_ref = prof.get('schema') or {}
        if not schema_ref.get('sha256') or not descriptor.get('revision'):
            return None
        try:
            client, target_ws = self._ensure_upstream_workspace(workspace_id, record.get('title') or '物质点模拟')
        except SolverIntegrationError as error:
            if error.code == "REQUEST_OUTCOME_UNKNOWN":
                raise
            return None
        def build_and_validate(active_client: SolverIntegrationClient, active_ws: str):
            doc = self._reconstruct_document_from_validation(active_client, identity, workspace_id, validation_id)
            if doc is None:
                snap_dir = self._find_job_snapshot_dir(identity, workspace_id, validation_id)
                if snap_dir is not None:
                    doc = self._reconstruct_document_from_snapshot_dir(active_client, snap_dir)
            if doc is None:
                return None, None
            env_req = dict(
                protocol_version=str(descriptor.get('protocol_version') or '1.0.0'),
                workspace_id=active_ws,
                solver=dict(
                    id=descriptor['solver']['id'],
                    version=descriptor['solver']['version'],
                    build=descriptor['solver']['build'],
                    descriptor_revision=descriptor['revision'],
                ),
                operation_id=str(job.get('operation_id') or 'solve'),
                profile=dict(
                    id=prof['id'],
                    version=prof['version'],
                    schema_sha256=schema_ref['sha256'],
                ),
                document=doc,
                required_features=[],
            )
            return env_req, active_client.validate(env_req)

        try:
            envelope, validated = build_and_validate(client, target_ws)
        except SolverIntegrationError as val_err:
            if val_err.code == 'REQUEST_OUTCOME_UNKNOWN':
                raise
            if self._workspace_missing(val_err):
                try:
                    client, target_ws = self._register_recovery_workspace(workspace_id, record.get('title') or '物质点模拟')
                    envelope, validated = build_and_validate(client, target_ws)
                except SolverIntegrationError as recovery_error:
                    if recovery_error.code == "REQUEST_OUTCOME_UNKNOWN":
                        raise
                    return None
            else:
                return None
        if envelope is None or not isinstance(validated, dict) or validated.get('status') != 'valid' or not validated.get('validation_id'):
            return None
        self.observe('POST', '/solver/v1/validations', envelope, validated, workspace=target_ws)
        return validated['validation_id'], target_ws

    def retry(self, identity, payload, workspace=''):
        if self.legacy.has(identity):
            self._legacy_managed(self.legacy.detail(identity), workspace)
            raise ValueError('旧版作业没有可重用的公共校验，请在对话中重新校验后提交。')
        record = self._record(identity, workspace)
        job = record['response']
        if job['status'] not in TERMINAL_ALL:
            raise ValueError('请等待作业结束后再重试。')
        raw_key = payload.get('idempotency_key') if isinstance(payload, dict) else None
        if raw_key is None:
            raw_key = uuid4().hex
        if not isinstance(raw_key, str) or not raw_key.strip() or len(raw_key) > 200:
            raise ValueError('重试需要有效的幂等标识。')
        # A retry nonce cannot collide with the original submission's key.
        # Transport retries reuse this derived key; only the upstream deduplicates.
        key = 'retry-' + hashlib.sha256((identity + ':' + raw_key).encode('utf-8')).hexdigest()
        with self.lock:
            existing_retry_id = (self.index.get('retry_jobs') or {}).get(key)
            if existing_retry_id and existing_retry_id in self.index['jobs']:
                existing_rec = self.index['jobs'][existing_retry_id]
                return self._managed(existing_retry_id, existing_rec)
        title = record['title'] + '（重试）'
        validation_id = job.get('validation_id')
        target_ws = record['workspace_id']
        revalidated_used = False
        response = None
        if validation_id:
            try:
                response = self.client(target_ws).submit(validation_id, key, title=title)
            except SolverIntegrationError as error:
                if response is None:
                    revalidate = self._workspace_missing(error) or error.code in (
                        'REVALIDATE', 'RULES_CHANGED', 'INPUT_CHANGED', 'VALIDATION_EXPIRED',
                        'VALIDATION_NOT_FOUND', 'REVALIDATION_REQUIRED',
                    ) or (
                        error.status == 404 and error.code == 'OBJECT_NOT_FOUND'
                        and str(error).casefold() in (
                            'validation deleted', 'validation missing', 'validation not found',
                            'submit a valid validation_id from this workspace.',
                        )
                    )
                    if revalidate:
                        rebuilt = self._revalidate_from_snapshot(identity, record)
                        if rebuilt is not None:
                            new_val_id, target_ws = rebuilt
                            revalidated_used = True
                            try:
                                response = self.client(target_ws).submit(new_val_id, key, title=title)
                            except SolverIntegrationError as submit_err:
                                error = submit_err
                    if response is None:
                        if error.code == 'REQUEST_OUTCOME_UNKNOWN':
                            raise error
                        revalidate = revalidate or error.code in ('SOLVER_IDENTITY_MISMATCH', 'OBJECT_NOT_FOUND')
                        message = (
                            '原作业的冻结校验已无法提交，且外部源文件与内部运行输入快照均无法重建输入。请在对话中重新校验后提交。'
                            if revalidate else '重试提交失败，请稍后再试；若持续失败，请查看计算服务诊断。'
                        )
                        raise SolverIntegrationError(error.status or 502, dict(
                            code='RETRY_REVALIDATION_REQUIRED' if revalidate else 'RETRY_SUBMISSION_FAILED',
                            message=message, retryable=error.retryable and not revalidate,
                            details=dict(upstream_code=error.code))) from error
        else:
            rebuilt = self._revalidate_from_snapshot(identity, record)
            if rebuilt is None:
                raise ValueError('原作业缺少冻结校验记录且运行输入快照不可用，请在对话中重新校验后提交。')
            new_val_id, target_ws = rebuilt
            revalidated_used = True
            response = self.client(target_ws).submit(new_val_id, key, title=title)
        new_identity = response['job_id']
        if new_identity == identity:
            raise ValueError('求解服务未创建新的重试作业，请查看计算服务诊断。')
        with self.lock:
            if new_identity not in self.index['jobs']:
                self.index['jobs'][new_identity] = dict(response=response, workspace_id=target_ws,
                    title=title, parent_job_id=identity, observed_at=datetime.now(timezone.utc).isoformat())
                if revalidated_used:
                    self.index.setdefault('retry_jobs', {})[key] = new_identity
                write(self.root / 'solver-public-index.json', self.index)
            elif revalidated_used and self.index.get('retry_jobs', {}).get(key) != new_identity:
                self.index.setdefault('retry_jobs', {})[key] = new_identity
                write(self.root / 'solver-public-index.json', self.index)
            managed_retry = self._managed(new_identity, self._record(new_identity, target_ws))
        self._invalidate_active_refresh(new_identity)
        return managed_retry

    def metadata(self, identity, payload, workspace=''):
        legacy = self.legacy.has(identity)
        job = self.detail(identity, workspace) if legacy else self._managed(identity, self._record(identity, workspace))
        changes = {}
        if 'title' in payload:
            title = payload['title']
            if not isinstance(title, str) or not 1 <= len(title.strip()) <= 160:
                raise ValueError('作业名称需要 1 至 160 个字符。')
            changes['title'] = title.strip()
        if 'archived' in payload:
            if type(payload['archived']) is not bool:
                raise ValueError('归档设置必须为布尔值。')
            if job['status'] in ACTIVE:
                raise ValueError('进行中的作业不能归档。')
            changes['archived'] = payload['archived']
        with self.lock:
            target = self.index.setdefault('legacy_metadata', {}).setdefault(identity, {}) if legacy else self.index['jobs'][identity]
            target.update(changes)
            write(self.root / 'solver-public-index.json', self.index)
            return self._legacy_managed(job, workspace) if legacy else self._managed(identity, self._record(identity, workspace))

    def manifest(self, identity, workspace='', revision=None):
        record = self._record(identity, workspace)
        client = self.client(record['workspace_id'])
        manifest = client.results(identity, revision=revision)
        self.observe('GET', '/solver/v1/jobs/' + identity + '/results', {}, manifest)
        return client, manifest

    def materialize_results(self, identity, workspace=''):
        record = self._record(identity, workspace)
        if record['response']['solver'].get('id') not in {'mpm.implicit.solid', 'mpm.unified.implicit'}:
            raise ValueError('当前作业使用原有结果目录。')
        local = self.index['workspaces'].get(record['workspace_id'], {}).get('local_directory')
        if not local or not Path(local).is_dir():
            raise ValueError('当前作业没有可用的本地工作目录。')
        root = Path(local).resolve()
        if not identity.startswith('job-') or not all(c in '0123456789abcdef' for c in identity[4:]):
            raise ValueError('结果作业标识无效。')
        client, manifest = self.manifest(identity, workspace)
        target = root / 'results' / identity / manifest['revision']
        if not target.resolve().is_relative_to(root):
            raise ValueError('结果目录超出当前工作目录。')
        target.mkdir(parents=True, exist_ok=True)
        for asset in manifest['artifacts']:
            name = str(asset['display_name']).replace('\\', '/')
            rel = PurePosixPath(name)
            if not name or not rel.parts or any(p in ('', '.', '..') or ':' in p for p in rel.parts):
                raise ValueError('原始结果文件名无效。')
            destination = target.joinpath(*rel.parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            if not destination.resolve().is_relative_to(target.resolve()):
                raise ValueError('原始结果文件路径无效。')
            if destination.is_file():
                with destination.open('rb') as stream:
                    if hashlib.file_digest(stream, 'sha256').hexdigest() == asset['sha256']:
                        continue
                raise ValueError('本地已有不同内容的同名结果文件，未覆盖。')
            client.download_artifact(asset['artifact_id'], destination, asset['sha256'])
        write(target / 'result-manifest.json', manifest)
        return dict(path=str(target))

    def artifact(self, artifact_id, workspace=''):
        with self.lock:
            records = list(self.index['jobs'].items())
        for identity, record in records:
            if workspace and workspace != record['workspace_id']:
                continue
            if artifact_id not in record.get('manifest_summary', {}).get('artifact_ids', []):
                continue
            for artifact in self._stored_manifest(identity).get('artifacts', []):
                if artifact['artifact_id'] == artifact_id:
                    return self.client(record['workspace_id']), artifact
        raise KeyError('当前作业清单中找不到该结果资产。')

    @staticmethod
    def samples(client, dataset):
        index = dataset['sample_index']
        samples = client.artifact_json(index['artifact'])['samples'] if index.get('artifact') else index.get('inline', [])
        if len(samples) != index['count']:
            raise ValueError('公共结果样本索引不完整。')
        return samples

    @staticmethod
    def _datasets(manifest, phase):
        datasets = [dataset for dataset in manifest['datasets']
                    if dataset.get('id') != 'octree_topology'
                    and any(field['association']['spatial'] and field['association']['kind'] in {'particle', 'point', 'vertex', 'face'}
                            for field in dataset['fields'])]
        if phase != 'all':
            datasets = [dataset for dataset in datasets if dataset['id'] == phase]
        return datasets

    @staticmethod
    def _is_unified(manifest):
        solver = (manifest.get('provenance') or {}).get('solver') or manifest.get('solver') or {}
        return solver.get('id') == 'mpm.unified.implicit'

    @staticmethod
    def _fields(dataset, *, unified=False):
        result = []
        for field in dataset['fields']:
            source = field.get('semantics', {}).get('source_key', field['id'].split('.')[-1])
            if (not field['association']['spatial'] or field['association']['kind'] not in {'particle', 'point', 'vertex', 'face'}
                    or ((source in SUPPORT_FIELDS or field['id'].split('.')[-1] in SUPPORT_FIELDS)
                        and not (unified and source == 'volume' and dataset['id'].removeprefix('vtu:') in {'solid', 'water', 'fluid'}))):
                continue
            if not field['shape']:
                result.append(dict(key=field['id'], label=field['label'], unit=field['unit'], public_field_id=field['id']))
            elif len(field['shape']) in (1, 2):
                for index, name in enumerate(field['components']):
                    result.append(dict(key=field['id'] + '__component_' + str(index),
                        label=field['label'] + ' ' + name, unit=field['unit'],
                        public_field_id=field['id'], component=index, component_label=name))
                if field['shape'] == [3] and source in {'displacement', 'velocity'} and not any(
                        other['id'] == field['id'] + '_magnitude' for other in dataset['fields']):
                    result.append(dict(key=field['id'] + '__magnitude', label=field['label'],
                                       unit=field['unit'], public_field_id=field['id'], magnitude=True))
        return result

    def _rigid_geometry(self, client, manifest):
        key = (manifest.get('job_id'), manifest.get('revision'), tuple((a['artifact_id'], a['sha256']) for a in manifest.get('artifacts', [])
                    if PurePosixPath(a.get('display_name', '')).name == 'geometry_scene.json'))
        with self.lock:
            cached = self.rigid_geometry_cache.get(key)
        if cached is not None:
            return cached
        from . import rigid_display
        bodies = rigid_display.geometry(client, manifest)
        with self.lock:
            self.rigid_geometry_cache[key] = bodies
            if len(self.rigid_geometry_cache) > 8:
                self.rigid_geometry_cache.pop(next(iter(self.rigid_geometry_cache)))
        return bodies

    def _octree_cache_total_bytes(self) -> int:
        total = 0
        for item in self._octree_frame_cache.values():
            total += int(item.get('nbytes', 0))
        return total

    def _octree_boxes_cache_total_bytes(self) -> int:
        total = 0
        for item in self._octree_boxes_cache.values():
            total += int(item.get('nbytes', 0))
        return total

    def _cache_octree_boxes_entry(self, cache_key: tuple[str, str], entry: dict) -> dict:
        self._ensure_runtime_caches()
        if int(entry.get('nbytes', 0)) <= OCTREE_FRAME_CACHE_MAX_BYTES:
            with self.lock:
                self._octree_boxes_cache.pop(cache_key, None)
                self._octree_boxes_cache[cache_key] = entry
                while (
                    len(self._octree_boxes_cache) > OCTREE_FRAME_CACHE_SLOTS
                    or self._octree_boxes_cache_total_bytes() > OCTREE_FRAME_CACHE_MAX_BYTES
                ):
                    oldest = next(iter(self._octree_boxes_cache))
                    self._octree_boxes_cache.pop(oldest, None)
        return entry

    def _compute_cached_octree_boxes(
        self,
        artifact_id: str,
        sha256_hex: str,
        leaf_lower_m,
        leaf_size_m,
        *,
        max_level: int | None = None,
        axes_m: dict | None = None,
        topology_digest: str | None = None,
        grid_kind: str | None = None,
    ) -> dict:
        import numpy as np
        from particraft_preprocessing.octree_preview import (
            octree_leaf_boxes_digest,
            pack_octree_leaf_boxes_f32,
        )

        eff_lvl = int(max_level) if max_level is not None else 1
        resolved_kind = _resolve_leaf_grid_kind(grid_kind, eff_lvl)
        self._ensure_runtime_caches()
        cache_key = (str(artifact_id), str(sha256_hex))
        with self.lock:
            cached = self._octree_boxes_cache.get(cache_key)
            if cached is not None:
                if grid_kind is not None and cached.get('grid_kind') != resolved_kind:
                    cached['grid_kind'] = resolved_kind
                elif 'grid_kind' not in cached:
                    cached['grid_kind'] = resolved_kind
                self._octree_boxes_cache[cache_key] = self._octree_boxes_cache.pop(cache_key)
                return cached

        leaf_boxes_f32 = pack_octree_leaf_boxes_f32(leaf_lower_m, leaf_size_m)
        topo_digest = topology_digest or octree_leaf_boxes_digest(leaf_boxes_f32)
        bbox: list[list[float]] | None = None
        inferred_cells: list[int] | None = None
        if axes_m and all(isinstance(axes_m.get(a), list) and len(axes_m[a]) >= 2 for a in 'xyz'):
            bbox = [[float(axes_m[a][0]) for a in 'xyz'], [float(axes_m[a][-1]) for a in 'xyz']]
            inferred_cells = [len(axes_m[a]) - 1 for a in 'xyz']
        elif len(leaf_boxes_f32) > 0:
            lo_f = leaf_boxes_f32[:, :3]
            sz_f = leaf_boxes_f32[:, 3:]
            lo_min = lo_f.min(axis=0)
            hi_max = (lo_f + sz_f).max(axis=0)
            bbox = [[float(lo_min[i]) for i in range(3)], [float(hi_max[i]) for i in range(3)]]
            max_sz = sz_f.max(axis=0)
            inferred_cells = [
                max(1, int(round(float(hi_max[i] - lo_min[i]) / max(float(max_sz[i]), 1.0e-12))))
                for i in range(3)
            ]
        entry = dict(
            leaf_boxes_f32=leaf_boxes_f32,
            leaf_count=int(len(leaf_boxes_f32)),
            max_level=int(max_level) if max_level is not None else None,
            grid_kind=resolved_kind,
            topology_digest=topo_digest,
            bounding_box=bbox,
            cells=inferred_cells,
            axes_m=axes_m,
            nbytes=int(leaf_boxes_f32.nbytes),
        )
        return self._cache_octree_boxes_entry(cache_key, entry)

    def _compute_cached_octree_wireframe(
        self,
        artifact_id: str,
        sha256_hex: str,
        leaf_lower_m,
        leaf_size_m,
        *,
        max_level: int | None = None,
        axes_m: dict | None = None,
        grid_kind: str | None = None,
    ) -> dict:
        import numpy as np
        from particraft_preprocessing.octree_preview import octree_leaf_wireframe

        eff_lvl = int(max_level) if max_level is not None else 1
        resolved_kind = _resolve_leaf_grid_kind(grid_kind, eff_lvl)
        self._ensure_runtime_caches()
        cache_key = (str(artifact_id), str(sha256_hex))
        with self.lock:
            cached = self._octree_frame_cache.get(cache_key)
            if cached is not None:
                if grid_kind is not None and cached.get('grid_kind') != resolved_kind:
                    cached['grid_kind'] = resolved_kind
                elif 'grid_kind' not in cached:
                    cached['grid_kind'] = resolved_kind
                self._octree_frame_cache[cache_key] = self._octree_frame_cache.pop(cache_key)
                return cached

        lo_f64 = np.asarray(leaf_lower_m, dtype=np.float64)
        sz_f64 = np.asarray(leaf_size_m, dtype=np.float64)
        topo_digest = _octree_topology_digest(leaf_lower_m, leaf_size_m)
        pts_f32, edges_i32, total_edges = octree_leaf_wireframe(lo_f64, sz_f64, max_edges=None)
        if len(edges_i32) > 0:
            edges_f32 = np.ascontiguousarray(pts_f32[edges_i32].reshape(-1), dtype='<f4')
        else:
            edges_f32 = np.empty(0, dtype='<f4')

        bbox: list[list[float]] | None = None
        inferred_cells: list[int] | None = None
        if axes_m and all(isinstance(axes_m.get(a), list) and len(axes_m[a]) >= 2 for a in 'xyz'):
            bbox = [[float(axes_m[a][0]) for a in 'xyz'], [float(axes_m[a][-1]) for a in 'xyz']]
            inferred_cells = [len(axes_m[a]) - 1 for a in 'xyz']
        elif len(lo_f64) > 0:
            lo_min = lo_f64.min(axis=0)
            hi_max = (lo_f64 + sz_f64).max(axis=0)
            bbox = [[float(lo_min[i]) for i in range(3)], [float(hi_max[i]) for i in range(3)]]
            max_sz = sz_f64.max(axis=0)
            inferred_cells = [
                max(1, int(round(float(hi_max[i] - lo_min[i]) / max(float(max_sz[i]), 1.0e-12))))
                for i in range(3)
            ]

        entry = dict(
            edges_f32=edges_f32,
            total_edges=int(total_edges),
            leaf_count=int(len(lo_f64)),
            max_level=int(max_level) if max_level is not None else None,
            grid_kind=resolved_kind,
            topology_digest=topo_digest,
            bounding_box=bbox,
            cells=inferred_cells,
            axes_m=axes_m,
            nbytes=int(edges_f32.nbytes),
        )
        if entry['nbytes'] <= OCTREE_FRAME_CACHE_MAX_BYTES:
            with self.lock:
                self._octree_frame_cache[cache_key] = entry
                while (
                    len(self._octree_frame_cache) > OCTREE_FRAME_CACHE_SLOTS
                    or self._octree_cache_total_bytes() > OCTREE_FRAME_CACHE_MAX_BYTES
                ):
                    oldest = next(iter(self._octree_frame_cache))
                    self._octree_frame_cache.pop(oldest, None)
        return entry

    @staticmethod
    def _find_static_topology_artifact(manifest: dict) -> dict | None:
        for art in manifest.get('artifacts', []):
            if not isinstance(art, dict):
                continue
            name = PurePosixPath(str(art.get('display_name', '')).replace('\\', '/')).name
            if art.get('role') == 'static-topology' or name == 'static_topology.npz':
                if art.get('artifact_id') and art.get('sha256'):
                    return art
        return None

    def _load_static_topology_info(self, client, manifest: dict) -> dict | None:
        self._ensure_runtime_caches()
        topo_art = self._find_static_topology_artifact(manifest)
        if topo_art is None:
            return None
        cache_key = (str(topo_art['artifact_id']), str(topo_art['sha256']))
        with self.lock:
            if cache_key in self._static_topo_cache:
                val = self._static_topo_cache.pop(cache_key)
                self._static_topo_cache[cache_key] = val
                return val

        import numpy as np

        try:
            content = client.artifact_content(topo_art['artifact_id'], topo_art['sha256'])
            with np.load(BytesIO(content), allow_pickle=False) as st:
                files = set(st.files)
                axes_m: dict[str, list[float]] | None = None
                if {'grid_axes_x_m', 'grid_axes_y_m', 'grid_axes_z_m'}.issubset(files):
                    cand_axes = {
                        a: np.asarray(st[f'grid_axes_{a}_m'], dtype=np.float64).tolist()
                        for a in 'xyz'
                    }
                    if all(len(cand_axes[a]) >= 2 for a in 'xyz'):
                        axes_m = cand_axes
                has_leaves = 'octree_leaf_lower_m' in files and 'octree_leaf_size_m' in files
                raw_kind: str | None = None
                if 'grid_kind' in files:
                    raw_kind = str(np.asarray(st['grid_kind']).item()).strip().lower()
                if raw_kind is None:
                    g_kind = 'octree' if has_leaves else 'uniform'
                elif raw_kind == 'rectilinear':
                    g_kind = 'orthogonal'
                else:
                    g_kind = raw_kind
                cells: list[int] | None = None
                bbox: list[list[float]] | None = None
                if axes_m is not None:
                    cells = [len(axes_m[a]) - 1 for a in 'xyz']
                    bbox = [[float(axes_m[a][0]) for a in 'xyz'], [float(axes_m[a][-1]) for a in 'xyz']]

                ports: list[dict] = []
                if 'boundary_ports_json' in files:
                    try:
                        parsed_ports = json.loads(str(np.asarray(st['boundary_ports_json']).item()))
                        if isinstance(parsed_ports, list):
                            ports = parsed_ports
                    except Exception:
                        ports = []

                oct_entry: dict | None = None
                if has_leaves:
                    lo = np.array(st['octree_leaf_lower_m'], copy=True)
                    sz = np.array(st['octree_leaf_size_m'], copy=True)
                    if 'octree_max_level' in files:
                        max_lvl = int(np.asarray(st['octree_max_level']).item())
                    elif g_kind in ('uniform', 'orthogonal'):
                        max_lvl = 0
                    else:
                        max_lvl = 1
                    g_kind = _resolve_leaf_grid_kind(raw_kind, max_lvl)
                    oct_entry = self._compute_cached_octree_boxes(
                        cache_key[0], cache_key[1], lo, sz,
                        max_level=max_lvl, axes_m=axes_m, grid_kind=g_kind,
                    )
                    if bbox is None:
                        bbox = oct_entry.get('bounding_box')
                    if cells is None:
                        cells = oct_entry.get('cells')

                info: dict | None = None
                if bbox is not None or oct_entry is not None:
                    info = dict(
                        kind=g_kind,
                        axes_m=axes_m,
                        cells=cells,
                        bounding_box=bbox,
                        boundary_ports=ports,
                        octree=oct_entry,
                    )
        except Exception:
            info = None

        with self.lock:
            self._static_topo_cache[cache_key] = info
            if len(self._static_topo_cache) > 16:
                self._static_topo_cache.pop(next(iter(self._static_topo_cache)), None)
        return info

    @staticmethod
    def _assemble_octree_domain(
        oct_entry: dict,
        *,
        static_info: dict | None,
        base_dom: dict | None,
        include_inline_edges: bool,
    ) -> dict:
        base_dom = base_dom if isinstance(base_dom, dict) else {}
        base_grid = base_dom.get('grid') if isinstance(base_dom.get('grid'), dict) else {}
        axes_m = oct_entry.get('axes_m')
        if axes_m is None and static_info is not None:
            axes_m = static_info.get('axes_m')
        if axes_m is None:
            axes_m = base_grid.get('axes_m')

        cells = oct_entry.get('cells')
        if cells is None and static_info is not None:
            cells = static_info.get('cells')
        if cells is None and isinstance(base_grid.get('cells'), list):
            cells = list(base_grid['cells'])
        if cells is None and axes_m and all(isinstance(axes_m.get(a), list) and len(axes_m[a]) >= 2 for a in 'xyz'):
            cells = [len(axes_m[a]) - 1 for a in 'xyz']

        bbox = None
        if axes_m and all(isinstance(axes_m.get(a), list) and len(axes_m[a]) >= 2 for a in 'xyz'):
            bbox = [[float(axes_m[a][0]) for a in 'xyz'], [float(axes_m[a][-1]) for a in 'xyz']]
        if bbox is None and static_info is not None and static_info.get('bounding_box') is not None:
            bbox = static_info['bounding_box']
        if bbox is None and isinstance(base_dom.get('bounding_box'), list) and len(base_dom['bounding_box']) == 2:
            bbox = base_dom['bounding_box']
        if bbox is None:
            bbox = oct_entry.get('bounding_box') or [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]

        max_lvl = oct_entry.get('max_level')
        if max_lvl is None and static_info is not None and isinstance(static_info.get('octree'), dict):
            max_lvl = static_info['octree'].get('max_level')
        if max_lvl is None:
            max_lvl = int(base_grid.get('max_level', 1))

        cand_kind = oct_entry.get('grid_kind')
        if cand_kind is None and static_info is not None:
            cand_kind = static_info.get('kind')
        if cand_kind is None:
            cand_kind = base_grid.get('kind')
        resolved_kind = _resolve_leaf_grid_kind(cand_kind, int(max_lvl))

        leaf_count = int(oct_entry['leaf_count'])
        grid_doc: dict = dict(
            kind=resolved_kind,
            cells=cells or [1, 1, 1],
            cell_count=leaf_count,
            leaf_count=leaf_count,
            max_level=int(max_lvl),
            topology_digest=oct_entry['topology_digest'],
        )
        if 'total_edges' in oct_entry and oct_entry['total_edges'] is not None:
            grid_doc['total_edges'] = int(oct_entry['total_edges'])
        if axes_m is not None:
            if sum(len(axes_m.get(a) or ()) for a in 'xyz') <= 600:
                grid_doc['axes_m'] = axes_m
        # Never inline edges_m JSON array (on-demand GET /v1/jobs/{id}/grid serves 100% <f4 leaf_boxes).

        ports = base_dom.get('boundary_ports')
        if not isinstance(ports, list) or not ports:
            ports = (static_info or {}).get('boundary_ports') or []
        outlets = base_dom.get('outlet_planes')
        if not isinstance(outlets, list):
            outlets = []
        fixed = base_dom.get('fixed_planes')
        if not isinstance(fixed, list):
            fixed = []

        return dict(
            solver=str(base_dom.get('solver') or 'mpm'),
            source=str(base_dom.get('source') or 'input'),
            units='m',
            bounding_box=bbox,
            bounds_m=[float(v) for v in (*bbox[0], *bbox[1])],
            fixed_planes=list(fixed),
            outlet_planes=list(outlets),
            boundary_ports=list(ports),
            grid=grid_doc,
        )

    def _resolve_results_computational_domain(
        self, identity: str, client, manifest: dict, workspace: str = ''
    ) -> dict | None:
        record = self._record(identity, workspace)
        summary, _ = self._ensure_input_summary(identity, record, workspace=workspace)
        base_dom = summary.get('computational_domain') if isinstance(summary, dict) else None
        static_info = self._load_static_topology_info(client, manifest)
        if static_info is not None:
            if static_info.get('octree') is not None:
                return self._assemble_octree_domain(
                    static_info['octree'],
                    static_info=static_info,
                    base_dom=base_dom,
                    include_inline_edges=False,
                )
            axes_m = static_info.get('axes_m')
            bbox = static_info.get('bounding_box')
            cells = static_info.get('cells')
            if axes_m is not None and bbox is not None and cells is not None:
                kind = static_info['kind'] if static_info['kind'] in ('uniform', 'orthogonal') else 'uniform'
                cell_total = math.prod(cells)
                ports = (base_dom or {}).get('boundary_ports') or static_info.get('boundary_ports') or []
                outlets = (base_dom or {}).get('outlet_planes') or []
                fixed = (base_dom or {}).get('fixed_planes') or []
                return dict(
                    solver='mpm',
                    source='input',
                    units='m',
                    bounding_box=bbox,
                    bounds_m=[float(v) for v in (*bbox[0], *bbox[1])],
                    fixed_planes=list(fixed),
                    outlet_planes=list(outlets),
                    boundary_ports=list(ports),
                    grid=dict(kind=kind, cells=cells, cell_count=cell_total, leaf_count=cell_total, max_level=0, axes_m=axes_m),
                )
        if isinstance(base_dom, dict):
            dom_out = deepcopy(base_dom)
            _strip_inline_edges_from_domain(dom_out)
            bbox = dom_out.get('bounding_box')
            if isinstance(bbox, list) and len(bbox) == 2 and 'bounds_m' not in dom_out:
                dom_out['bounds_m'] = [float(v) for v in (*bbox[0], *bbox[1])]
            dom_out.setdefault('boundary_ports', [])
            dom_out.setdefault('outlet_planes', [])
            return dom_out
        return None

    def _resolve_frame_octree_domain(
        self,
        identity: str,
        client,
        manifest: dict,
        candidates_at_coord: list[tuple[dict, dict]],
        workspace: str = '',
    ) -> tuple[dict | None, object]:
        import numpy as np

        self._ensure_runtime_caches()
        empty_edges = np.empty(0, dtype='<f4')

        ordered = sorted(
            candidates_at_coord,
            key=lambda pair: 0 if pair[0].get('id') == 'water' else (1 if pair[0].get('id') == 'solid' else 2),
        )
        step_oct_entry: dict | None = None
        for _, sample in ordered:
            reps = [
                r
                for r in sample.get('representations', [])
                if r.get('format_id') in ('mpm.unified.snapshot.npz', 'mpm.native.npz')
                and isinstance(r.get('artifact'), dict)
            ]
            if not reps:
                continue
            art = reps[0]['artifact']
            art_id = str(art.get('artifact_id') or '')
            art_sha = str(art.get('sha256') or '')
            if not art_id or not art_sha:
                continue
            art_key = (art_id, art_sha)
            with self.lock:
                cached_oct = self._octree_frame_cache.get(art_key)
                if cached_oct is not None:
                    self._octree_frame_cache[art_key] = self._octree_frame_cache.pop(art_key)
                    step_oct_entry = cached_oct
                    break
                known_no_oct = art_key in self._no_octree_artifacts
            if known_no_oct:
                continue
            try:
                raw_bytes = client.artifact_content(art_id, art_sha)
                with np.load(BytesIO(raw_bytes), allow_pickle=False) as z:
                    files = set(z.files)
                    if 'octree_leaf_lower_m' in files and 'octree_leaf_size_m' in files:
                        lo = np.array(z['octree_leaf_lower_m'], copy=True)
                        sz = np.array(z['octree_leaf_size_m'], copy=True)
                        ml: int | None = None
                        if 'octree_max_level' in files:
                            ml = int(np.asarray(z['octree_max_level']).item())
                        step_axes: dict[str, list[float]] | None = None
                        if {'grid_axes_x_m', 'grid_axes_y_m', 'grid_axes_z_m'}.issubset(files):
                            cand_axes = {
                                a: np.asarray(z[f'grid_axes_{a}_m'], dtype=np.float64).tolist()
                                for a in 'xyz'
                            }
                            if all(len(cand_axes[a]) >= 2 for a in 'xyz'):
                                step_axes = cand_axes
                        step_rk: str | None = None
                        if 'grid_kind' in files:
                            step_rk = str(np.asarray(z['grid_kind']).item()).strip().lower()
                        step_oct_entry = self._compute_cached_octree_wireframe(
                            art_id, art_sha, lo, sz, max_level=ml, axes_m=step_axes, grid_kind=step_rk
                        )
                        break
                with self.lock:
                    self._no_octree_artifacts[art_key] = True
                    if len(self._no_octree_artifacts) > 256:
                        self._no_octree_artifacts.pop(next(iter(self._no_octree_artifacts)), None)
            except Exception:
                continue

        static_info = self._load_static_topology_info(client, manifest)
        record = self._record(identity, workspace)
        summary = record.get('input_summary')
        if summary is None and (step_oct_entry is not None or static_info is not None):
            summary, _ = self._ensure_input_summary(identity, record, workspace=workspace)
        base_dom = summary.get('computational_domain') if isinstance(summary, dict) else None

        active_oct = step_oct_entry
        if active_oct is None and static_info is not None:
            active_oct = static_info.get('octree')

        if active_oct is not None:
            if 'edges_f32' not in active_oct and 'leaf_boxes_f32' in active_oct:
                boxes = active_oct['leaf_boxes_f32']
                active_oct = self._compute_cached_octree_wireframe(
                    f"static-boxes:{active_oct['topology_digest']}",
                    active_oct['topology_digest'],
                    boxes[:, :3],
                    boxes[:, 3:],
                    max_level=active_oct.get('max_level'),
                    axes_m=active_oct.get('axes_m'),
                    grid_kind=active_oct.get('grid_kind'),
                )
            dom = self._assemble_octree_domain(
                active_oct,
                static_info=static_info,
                base_dom=base_dom,
                include_inline_edges=False,
            )
            return (dom, active_oct['edges_f32'])

        if static_info is not None and static_info.get('axes_m') is not None and static_info.get('bounding_box') is not None:
            axes_m = static_info['axes_m']
            bbox = static_info['bounding_box']
            cells = static_info['cells'] or [len(axes_m[a]) - 1 for a in 'xyz']
            kind = static_info['kind'] if static_info['kind'] in ('uniform', 'orthogonal') else 'uniform'
            ports = (base_dom or {}).get('boundary_ports') or static_info.get('boundary_ports') or []
            outlets = (base_dom or {}).get('outlet_planes') or []
            fixed = (base_dom or {}).get('fixed_planes') or []
            grid_sub: dict = dict(kind=kind, cells=cells, cell_count=math.prod(cells))
            if sum(len(axes_m.get(a) or ()) for a in 'xyz') <= 600:
                grid_sub['axes_m'] = axes_m
            return (
                dict(
                    solver='mpm',
                    source='input',
                    units='m',
                    bounding_box=bbox,
                    bounds_m=[float(v) for v in (*bbox[0], *bbox[1])],
                    fixed_planes=list(fixed),
                    outlet_planes=list(outlets),
                    boundary_ports=list(ports),
                    grid=grid_sub,
                ),
                empty_edges,
            )

        if isinstance(base_dom, dict):
            dom_copy = deepcopy(base_dom)
            if isinstance(dom_copy.get('grid'), dict):
                dom_copy['grid'] = dict(dom_copy['grid'])
                dom_copy['grid'].pop('edges_m', None)
                axes_c = dom_copy['grid'].get('axes_m')
                if isinstance(axes_c, dict) and sum(len(axes_c.get(a) or ()) for a in 'xyz') > 600:
                    dom_copy['grid'].pop('axes_m', None)
            bbox_c = dom_copy.get('bounding_box')
            if isinstance(bbox_c, list) and len(bbox_c) == 2 and 'bounds_m' not in dom_copy:
                dom_copy['bounds_m'] = [float(v) for v in (*bbox_c[0], *bbox_c[1])]
            dom_copy.setdefault('boundary_ports', [])
            dom_copy.setdefault('outlet_planes', [])
            return (dom_copy, empty_edges)

        return (None, empty_edges)

    def results(self, identity, phase='all', workspace=''):
        if self.legacy.has(identity):
            return self.legacy.results(identity, phase)
        client, manifest = self.manifest(identity, workspace)
        datasets = self._datasets(manifest, phase)
        indexed = [(dataset, self.samples(client, dataset)) for dataset in datasets]
        coordinates = sorted({tuple(sorted(sample['coordinates'].items())) for _, samples in indexed for sample in samples})
        unified = self._is_unified(manifest)
        fields_by_phase = {dataset['id']: self._fields(dataset, unified=unified) for dataset in datasets}
        fields = [field for values in fields_by_phase.values() for field in values]
        fields = list({field['key']: field for field in fields}.values())
        frames = []
        time_axes = {axis['id'] for dataset in datasets for axis in dataset['axes'] if axis['kind'] == 'time' and axis['unit'] == 's'}
        for index, coordinate in enumerate(coordinates):
            values = dict(coordinate)
            time_values = [values[name] for name in time_axes if name in values]
            frame = dict(frame_id=str(index), frame_index=index, coordinates=values)
            if len(time_values) == 1:
                frame.update(time=time_values[0], time_unit='s')
            frames.append(frame)
        comp_domain = self._resolve_results_computational_domain(identity, client, manifest, workspace=workspace)
        rigid_bodies, rigid_diagnostic = [], None
        try:
            rigid_bodies = self._rigid_geometry(client, manifest)
            if not rigid_bodies and (self._record(identity, workspace).get('input_summary') or {}).get('rigid_contact_bodies'):
                rigid_diagnostic = 'Public rigid scene is missing.'
        except (ValueError, KeyError, TypeError, OSError, EOFError, BadZipFile, ImportError, SolverIntegrationError) as error:
            rigid_diagnostic = str(error)
        return dict(job_id=identity, status='complete' if manifest['complete'] else 'partial',
                    rigid_bodies=rigid_bodies, rigid_diagnostic=rigid_diagnostic,
                    computational_domain=comp_domain,
                    public_manifest=manifest, fields=fields, fields_by_phase=fields_by_phase,
                    phases=[dataset['id'] for dataset in datasets], phase=phase, frames=frames,
                    frame_count=len(frames), artifacts=[dict(artifact, filename=artifact.get('display_name', artifact['artifact_id']),
                        file_id=artifact['artifact_id']) for artifact in manifest['artifacts']])

    def _find_job_output_dir(self, identity: str, workspace_id: str) -> Path | None:
        raw_id = identity[4:] if identity.startswith('job-') else identity
        job_names = [identity]
        if raw_id != identity:
            job_names.append(raw_id)
        for root_dir in self._candidate_service_roots_for_job(workspace_id):
            if not root_dir.is_dir():
                continue
            ws_candidates: list[Path] = []
            if workspace_id:
                ws_candidates.append(root_dir / 'workspaces' / workspace_id)
            ws_parent = root_dir / 'workspaces'
            for sub in self._list_workspace_subdirs_cached(ws_parent):
                if sub not in ws_candidates:
                    ws_candidates.append(sub)
            for ws_dir in ws_candidates:
                for jname in job_names:
                    for rel in ('output', 'run/output', 'results', ''):
                        cand = (ws_dir / 'jobs' / jname / rel) if rel else (ws_dir / 'jobs' / jname)
                        if cand.is_dir() and ((cand / 'static_topology.npz').is_file() or any(cand.glob('step-*'))):
                            return cand
        return None

    def grid(self, identity, frame_index: int = 0, workspace: str = '', *, binary: bool = True, revision=None):
        """Serve 100% full-fidelity <f4 (N_leaf, 6) leaf_boxes via MPB1 on demand for GET /v1/jobs/{id}/grid."""
        import numpy as np
        from particraft_preprocessing.octree_preview import (
            octree_leaf_boxes_digest,
            pack_axes_leaf_boxes_f32,
            pack_octree_leaf_boxes_f32,
        )

        if frame_index < 0:
            raise ValueError('网格帧索引不能为负数。')
        self._ensure_runtime_caches()
        client, manifest = self.manifest(identity, workspace, revision=revision)
        record = self._record(identity, workspace)
        workspace_id = record.get('workspace_id', '')

        # Compute target coordinate from particle datasets if present
        datasets = self._datasets(manifest, 'all')
        indexed = [(dataset, self.samples(client, dataset)) for dataset in datasets]
        coordinates = sorted({tuple(sorted(sample['coordinates'].items())) for _, samples in indexed for sample in samples})
        target_coord_tuple = coordinates[frame_index] if (0 <= frame_index < len(coordinates)) else None
        target_coord_dict = dict(target_coord_tuple) if target_coord_tuple is not None else {}

        leaf_boxes_f32 = None
        topo_digest = ''
        grid_kind = 'uniform'
        max_level = 0
        bbox = None
        axes_m = None

        # 1) Priority 1: Local job output directory (.npz direct read)
        local_out = self._find_job_output_dir(identity, workspace_id)
        if local_out is not None:
            step_dirs = sorted(p for p in local_out.glob('step-*') if p.is_dir())
            chosen_step_dir = None
            target_step = target_coord_dict.get('step')
            if isinstance(target_step, int):
                cand_step = local_out / f'step-{target_step:06d}'
                if cand_step.is_dir():
                    chosen_step_dir = cand_step
            if chosen_step_dir is None and 0 <= frame_index < len(step_dirs):
                chosen_step_dir = step_dirs[frame_index]
            if chosen_step_dir is not None:
                for snap_name in ('water_state.npz', 'solid_state.npz'):
                    sp = chosen_step_dir / snap_name
                    if not sp.is_file():
                        continue
                    try:
                        with np.load(sp, allow_pickle=False) as z:
                            files = set(z.files)
                            if 'octree_leaf_lower_m' in files and 'octree_leaf_size_m' in files:
                                lo = z['octree_leaf_lower_m']
                                sz = z['octree_leaf_size_m']
                                ml = int(np.asarray(z['octree_max_level']).item()) if 'octree_max_level' in files else 1
                                raw_k: str | None = None
                                if 'grid_kind' in files:
                                    raw_k = str(np.asarray(z['grid_kind']).item()).strip().lower()
                                elif ml == 0 and (local_out / 'static_topology.npz').is_file():
                                    try:
                                        with np.load(local_out / 'static_topology.npz', allow_pickle=False) as st0:
                                            if 'grid_kind' in st0.files:
                                                raw_k = str(np.asarray(st0['grid_kind']).item()).strip().lower()
                                    except Exception:
                                        raw_k = None
                                resolved_k = _resolve_leaf_grid_kind(raw_k, ml)
                                entry = self._compute_cached_octree_boxes(
                                    str(sp.resolve()), str(int(sp.stat().st_mtime_ns)), lo, sz,
                                    max_level=ml, grid_kind=resolved_k,
                                )
                                leaf_boxes_f32 = entry['leaf_boxes_f32']
                                topo_digest = entry['topology_digest']
                                grid_kind = entry.get('grid_kind') or resolved_k
                                max_level = ml
                                bbox = entry.get('bounding_box')
                                break
                    except Exception:
                        continue
            if leaf_boxes_f32 is None and (local_out / 'static_topology.npz').is_file():
                st_path = local_out / 'static_topology.npz'
                try:
                    with np.load(st_path, allow_pickle=False) as st:
                        files = set(st.files)
                        if {'grid_axes_x_m', 'grid_axes_y_m', 'grid_axes_z_m'}.issubset(files):
                            axes_m = {a: np.asarray(st[f'grid_axes_{a}_m'], dtype=np.float64).tolist() for a in 'xyz'}
                        raw_st_k: str | None = None
                        if 'grid_kind' in files:
                            raw_st_k = str(np.asarray(st['grid_kind']).item()).strip().lower()
                        if 'octree_leaf_lower_m' in files and 'octree_leaf_size_m' in files:
                            lo = st['octree_leaf_lower_m']
                            sz = st['octree_leaf_size_m']
                            norm_st_k = 'orthogonal' if raw_st_k == 'rectilinear' else raw_st_k
                            if 'octree_max_level' in files:
                                ml = int(np.asarray(st['octree_max_level']).item())
                            elif norm_st_k in ('uniform', 'orthogonal'):
                                ml = 0
                            else:
                                ml = 1
                            resolved_k = _resolve_leaf_grid_kind(raw_st_k, ml)
                            entry = self._compute_cached_octree_boxes(
                                str(st_path.resolve()), str(int(st_path.stat().st_mtime_ns)), lo, sz,
                                max_level=ml, axes_m=axes_m, grid_kind=resolved_k,
                            )
                            leaf_boxes_f32 = entry['leaf_boxes_f32']
                            topo_digest = entry['topology_digest']
                            grid_kind = entry.get('grid_kind') or resolved_k
                            max_level = ml
                            bbox = entry.get('bounding_box')
                        elif axes_m is not None:
                            raw_k = raw_st_k or 'uniform'
                            grid_kind = 'orthogonal' if raw_k in ('rectilinear', 'orthogonal') else 'uniform'
                            max_level = 0
                            leaf_boxes_f32 = pack_axes_leaf_boxes_f32(axes_m['x'], axes_m['y'], axes_m['z'])
                            topo_digest = octree_leaf_boxes_digest(leaf_boxes_f32)
                            bbox = [[axes_m[a][0] for a in 'xyz'], [axes_m[a][-1] for a in 'xyz']]
                except Exception:
                    pass

        # 2) Priority 2: Remote / HTTP /solver/v1 octree_topology dataset via PCBF v1
        if leaf_boxes_f32 is None:
            oct_ds = next((ds for ds in manifest.get('datasets', []) if ds.get('id') == 'octree_topology'), None)
            if oct_ds is not None:
                oct_samples = self.samples(client, oct_ds)
                chosen_sample = None
                if target_coord_tuple is not None:
                    for s in oct_samples:
                        if tuple(sorted((s.get('coordinates') or {}).items())) == target_coord_tuple:
                            chosen_sample = s
                            break
                if chosen_sample is None and oct_samples:
                    chosen_sample = oct_samples[min(frame_index, len(oct_samples) - 1)]
                if chosen_sample is not None:
                    preview = client.preview(identity, dict(
                        dataset_id='octree_topology',
                        sample_id=chosen_sample['id'],
                        field_ids=list(chosen_sample.get('field_ids') or []),
                        accepted_formats=[dict(id='mpm.octree-leaves.binary', version='1.0.0')],
                        budget=dict(max_entities=BINARY_POINT_BUDGET, max_bytes=BINARY_BYTE_BUDGET),
                        required_features=[],
                    ))
                    reference = preview['representation']['artifact']
                    art_id = str(reference['artifact_id'])
                    art_sha = str(reference['sha256'])
                    cache_key = (f'pcbf-octree:{art_id}', art_sha)
                    with self.lock:
                        cached_oct = self._octree_boxes_cache.get(cache_key)
                        if cached_oct is not None:
                            self._octree_boxes_cache[cache_key] = self._octree_boxes_cache.pop(cache_key)
                    if cached_oct is not None:
                        leaf_boxes_f32 = cached_oct['leaf_boxes_f32']
                        topo_digest = cached_oct['topology_digest']
                        grid_kind = cached_oct.get('grid_kind') or 'octree'
                        max_level = int(cached_oct.get('max_level') or 0)
                        bbox = cached_oct.get('bounding_box')
                    else:
                        content = client.artifact_content(art_id, art_sha)
                        pcbf_header, pcbf_arrays = unpack_pcbf_v1(content)
                        lo = pcbf_arrays['leaf_lower_m']
                        sz = pcbf_arrays['leaf_size_m']
                        ml = int(pcbf_header.get('max_level', 0))
                        pcbf_raw_k = pcbf_header.get('grid_kind')
                        if pcbf_raw_k is None and ml == 0:
                            st_info = self._load_static_topology_info(client, manifest)
                            if st_info is not None:
                                pcbf_raw_k = st_info.get('kind')
                        resolved_k = _resolve_leaf_grid_kind(pcbf_raw_k, ml)
                        hdr_digest = pcbf_header.get('topology_digest')
                        entry = self._compute_cached_octree_boxes(
                            cache_key[0], cache_key[1], lo, sz,
                            max_level=ml,
                            topology_digest=str(hdr_digest) if isinstance(hdr_digest, str) and hdr_digest else None,
                            grid_kind=resolved_k,
                        )
                        dom_bounds = pcbf_header.get('domain_bounds_m')
                        if isinstance(dom_bounds, list) and len(dom_bounds) == 6:
                            entry['bounding_box'] = [
                                [float(dom_bounds[0]), float(dom_bounds[1]), float(dom_bounds[2])],
                                [float(dom_bounds[3]), float(dom_bounds[4]), float(dom_bounds[5])],
                            ]
                        leaf_boxes_f32 = entry['leaf_boxes_f32']
                        topo_digest = entry['topology_digest']
                        grid_kind = entry.get('grid_kind') or resolved_k
                        max_level = ml
                        bbox = entry.get('bounding_box')

        # 3) Priority 3: Fallback to target frame .npz artifact or static_topology.npz artifact
        if leaf_boxes_f32 is None:
            if target_coord_tuple is not None:
                cands = [
                    (dataset, sample)
                    for dataset, samples in indexed
                    for sample in samples
                    if tuple(sorted(sample['coordinates'].items())) == target_coord_tuple
                ]
                ordered = sorted(
                    cands,
                    key=lambda pair: 0 if pair[0].get('id') == 'water' else (1 if pair[0].get('id') == 'solid' else 2),
                )
                for _, sample in ordered:
                    reps = [
                        r for r in sample.get('representations', [])
                        if r.get('format_id') in ('mpm.unified.snapshot.npz', 'mpm.native.npz')
                        and isinstance(r.get('artifact'), dict)
                    ]
                    if not reps:
                        continue
                    art = reps[0]['artifact']
                    art_id = str(art.get('artifact_id') or '')
                    art_sha = str(art.get('sha256') or '')
                    if not art_id or not art_sha:
                        continue
                    art_key = (art_id, art_sha)
                    with self.lock:
                        cached_b = self._octree_boxes_cache.get(art_key)
                        if cached_b is not None:
                            self._octree_boxes_cache[art_key] = self._octree_boxes_cache.pop(art_key)
                            leaf_boxes_f32 = cached_b['leaf_boxes_f32']
                            topo_digest = cached_b['topology_digest']
                            grid_kind = cached_b.get('grid_kind') or 'octree'
                            max_level = int(cached_b.get('max_level') or 0)
                            bbox = cached_b.get('bounding_box')
                            axes_m = cached_b.get('axes_m') or axes_m
                            break
                        known_no = art_key in self._no_octree_artifacts
                    if known_no:
                        continue
                    try:
                        raw_bytes = client.artifact_content(art_id, art_sha)
                        with np.load(BytesIO(raw_bytes), allow_pickle=False) as z:
                            files = set(z.files)
                            if 'octree_leaf_lower_m' in files and 'octree_leaf_size_m' in files:
                                lo = np.array(z['octree_leaf_lower_m'], copy=True)
                                sz = np.array(z['octree_leaf_size_m'], copy=True)
                                ml = int(np.asarray(z['octree_max_level']).item()) if 'octree_max_level' in files else 1
                                step_rk: str | None = None
                                if 'grid_kind' in files:
                                    step_rk = str(np.asarray(z['grid_kind']).item()).strip().lower()
                                elif ml == 0:
                                    st_info = self._load_static_topology_info(client, manifest)
                                    if st_info is not None:
                                        step_rk = st_info.get('kind')
                                resolved_k = _resolve_leaf_grid_kind(step_rk, ml)
                                step_axes = None
                                if {'grid_axes_x_m', 'grid_axes_y_m', 'grid_axes_z_m'}.issubset(files):
                                    step_axes = {a: np.asarray(z[f'grid_axes_{a}_m'], dtype=np.float64).tolist() for a in 'xyz'}
                                entry = self._compute_cached_octree_boxes(
                                    art_id, art_sha, lo, sz, max_level=ml, axes_m=step_axes, grid_kind=resolved_k
                                )
                                leaf_boxes_f32 = entry['leaf_boxes_f32']
                                topo_digest = entry['topology_digest']
                                grid_kind = entry.get('grid_kind') or resolved_k
                                max_level = ml
                                bbox = entry.get('bounding_box')
                                axes_m = step_axes or axes_m
                                break
                        with self.lock:
                            self._no_octree_artifacts[art_key] = True
                            if len(self._no_octree_artifacts) > 256:
                                self._no_octree_artifacts.pop(next(iter(self._no_octree_artifacts)), None)
                    except Exception:
                        continue

        if leaf_boxes_f32 is None:
            static_info = self._load_static_topology_info(client, manifest)
            if static_info is not None:
                axes_m = static_info.get('axes_m') or axes_m
                if static_info.get('octree') is not None:
                    oct_e = static_info['octree']
                    leaf_boxes_f32 = oct_e['leaf_boxes_f32']
                    topo_digest = oct_e['topology_digest']
                    max_level = int(oct_e.get('max_level') or 0)
                    grid_kind = oct_e.get('grid_kind') or _resolve_leaf_grid_kind(static_info.get('kind'), max_level)
                    bbox = oct_e.get('bounding_box') or static_info.get('bounding_box')
                elif axes_m is not None:
                    grid_kind = static_info['kind'] if static_info['kind'] in ('uniform', 'orthogonal') else 'uniform'
                    max_level = 0
                    leaf_boxes_f32 = pack_axes_leaf_boxes_f32(axes_m['x'], axes_m['y'], axes_m['z'])
                    topo_digest = octree_leaf_boxes_digest(leaf_boxes_f32)
                    bbox = static_info.get('bounding_box')

        if leaf_boxes_f32 is None:
            summary, _ = self._ensure_input_summary(identity, record, workspace=workspace)
            base_grid = ((summary or {}).get('computational_domain') or {}).get('grid') or {}
            base_axes = base_grid.get('axes_m')
            if isinstance(base_axes, dict) and all(isinstance(base_axes.get(a), list) and len(base_axes[a]) >= 2 for a in 'xyz'):
                axes_m = base_axes
                grid_kind = str(base_grid.get('kind') or 'uniform')
                max_level = int(base_grid.get('max_level') or 0) if grid_kind == 'octree' else 0
                leaf_boxes_f32 = pack_axes_leaf_boxes_f32(axes_m['x'], axes_m['y'], axes_m['z'])
                topo_digest = octree_leaf_boxes_digest(leaf_boxes_f32)
                bbox = [[float(axes_m[a][0]) for a in 'xyz'], [float(axes_m[a][-1]) for a in 'xyz']]

        if leaf_boxes_f32 is None:
            leaf_boxes_f32 = np.empty((0, 6), dtype='<f4')
            topo_digest = octree_leaf_boxes_digest(leaf_boxes_f32)

        leaf_boxes_f32 = np.ascontiguousarray(leaf_boxes_f32, dtype='<f4')
        meta: dict = {
            'job_id': identity,
            'frame_index': int(frame_index),
            'grid_kind': grid_kind,
            'leaf_count': int(leaf_boxes_f32.shape[0]),
            'cell_count': int(leaf_boxes_f32.shape[0]),
            'max_level': int(max_level),
            'topology_digest': topo_digest,
            'bounding_box': bbox,
            'unit': 'm',
            'leaf_boxes_binary_view': {
                'offset': 0,
                'length': int(leaf_boxes_f32.size),
                'nbytes': int(leaf_boxes_f32.nbytes),
                'dtype': '<f4',
                'shape': [int(leaf_boxes_f32.shape[0]), 6],
                'unit': 'm',
            },
        }
        if axes_m is not None and sum(len(axes_m.get(a) or ()) for a in 'xyz') <= 600:
            meta['axes_m'] = axes_m
        if not binary:
            return dict(meta, leaf_boxes_m=leaf_boxes_f32.tolist())
        return _pack_mpb1_packet(meta, leaf_boxes_f32.tobytes())

    def _lightweight_frame_domain(self, identity: str, client, manifest: dict, workspace: str = '') -> dict | None:
        static_info = self._load_static_topology_info(client, manifest)
        record = self._record(identity, workspace)
        summary = record.get('input_summary')
        if summary is None and static_info is not None:
            summary, _ = self._ensure_input_summary(identity, record, workspace=workspace)
        base_dom = summary.get('computational_domain') if isinstance(summary, dict) else None
        if static_info is not None:
            if static_info.get('octree') is not None:
                dom = self._assemble_octree_domain(
                    static_info['octree'],
                    static_info=static_info,
                    base_dom=base_dom,
                    include_inline_edges=False,
                )
                if isinstance(dom.get('grid'), dict):
                    dom['grid'].pop('topology_digest', None)
                    if dom['grid'].get('kind') == 'octree':
                        dom['grid']['grid_deferred'] = True
                return dom
            if static_info.get('axes_m') is not None and static_info.get('bounding_box') is not None:
                axes_m = static_info['axes_m']
                bbox = static_info['bounding_box']
                cells = static_info['cells'] or [len(axes_m[a]) - 1 for a in 'xyz']
                kind = static_info['kind'] if static_info['kind'] in ('uniform', 'orthogonal') else 'uniform'
                ports = (base_dom or {}).get('boundary_ports') or static_info.get('boundary_ports') or []
                outlets = (base_dom or {}).get('outlet_planes') or []
                fixed = (base_dom or {}).get('fixed_planes') or []
                grid_sub: dict = dict(kind=kind, cells=cells, cell_count=math.prod(cells), leaf_count=math.prod(cells), max_level=0)
                if sum(len(axes_m.get(a) or ()) for a in 'xyz') <= 600:
                    grid_sub['axes_m'] = axes_m
                return dict(
                    solver='mpm',
                    source='input',
                    units='m',
                    bounding_box=bbox,
                    bounds_m=[float(v) for v in (*bbox[0], *bbox[1])],
                    fixed_planes=list(fixed),
                    outlet_planes=list(outlets),
                    boundary_ports=list(ports),
                    grid=grid_sub,
                )
        if isinstance(base_dom, dict):
            dom_copy = deepcopy(base_dom)
            _strip_inline_edges_from_domain(dom_copy)
            if isinstance(dom_copy.get('grid'), dict):
                axes_c = dom_copy['grid'].get('axes_m')
                if isinstance(axes_c, dict) and sum(len(axes_c.get(a) or ()) for a in 'xyz') > 600:
                    dom_copy['grid'].pop('axes_m', None)
            bbox_c = dom_copy.get('bounding_box')
            if isinstance(bbox_c, list) and len(bbox_c) == 2 and 'bounds_m' not in dom_copy:
                dom_copy['bounds_m'] = [float(v) for v in (*bbox_c[0], *bbox_c[1])]
            dom_copy.setdefault('boundary_ports', [])
            dom_copy.setdefault('outlet_planes', [])
            return dom_copy
        return None

    @staticmethod
    def _is_position_only_field(field_name: str | None, datasets: list[dict] | None = None) -> bool:
        if not field_name:
            return False
        if field_name == 'position':
            return True
        allowed = {'solid.position', 'water.position', 'fluid.position', 'rigid.position', 'rigid_surface.position', 'points.position'}
        if datasets:
            for ds in datasets:
                ds_id = ds.get('id')
                if isinstance(ds_id, str) and ds_id:
                    allowed.add(f'{ds_id}.position')
        return field_name in allowed

    @staticmethod
    def _resolve_dataset_requested_field(dataset: dict, default_field: str | None, phase_fields: dict[str, str] | None) -> str | None:
        if isinstance(phase_fields, dict) and phase_fields:
            ds_id = str(dataset.get('id') or '')
            candidates = [ds_id]
            if ds_id == 'water':
                candidates.append('fluid')
            elif ds_id == 'fluid':
                candidates.append('water')
            elif ds_id == 'rigid_surface':
                candidates.append('rigid')
            elif ds_id == 'rigid':
                candidates.append('rigid_surface')
            for p in dataset.get('phases') or ():
                if isinstance(p, str) and p and p not in candidates:
                    candidates.append(p)
            for cand in candidates:
                if cand and cand in phase_fields:
                    return phase_fields[cand] or None
            if default_field is not None:
                return default_field
            return phase_fields.get('solid') or phase_fields.get('water') or next(iter(phase_fields.values()), None)
        return default_field

    def frame(self, identity, index, phase='all', workspace='', *, binary=True, limit=0, revision=None, field=None, phase_fields=None, include_grid=False):
        if limit < 0:
            raise ValueError('显示粒子预算不能为负数。')
        if self.legacy.has(identity):
            return self.legacy.frame(identity, index, phase, binary=binary, limit=min(limit, DISPLAY_POINT_BUDGET))
        client, manifest = self.manifest(identity, workspace, revision=revision)
        datasets = self._datasets(manifest, phase)
        indexed = [(dataset, self.samples(client, dataset)) for dataset in datasets]
        coordinates = sorted({tuple(sorted(sample['coordinates'].items())) for _, samples in indexed for sample in samples})
        if index < 0 or index >= len(coordinates):
            raise ValueError('公共结果帧超出范围。')
        selected = [(dataset, sample) for dataset, samples in indexed for sample in samples
                    if tuple(sorted(sample['coordinates'].items())) == coordinates[index]]
        unified = self._is_unified(manifest)
        available_keys = {f['key'] for dataset in datasets for f in self._fields(dataset, unified=unified)}
        norm_field = field.strip() if isinstance(field, str) and field.strip() else None
        norm_pf: dict[str, str] | None = None
        if isinstance(phase_fields, dict) and phase_fields:
            norm_pf = {str(k).strip(): str(v).strip() for k, v in phase_fields.items() if str(k).strip() and str(v).strip()} or None
        if norm_field and not self._is_position_only_field(norm_field, datasets) and norm_field not in available_keys:
            raise ValueError('所选显示场不在当前结果字段目录中。')
        if norm_pf:
            for dataset in datasets:
                ds_req = self._resolve_dataset_requested_field(dataset, norm_field, norm_pf)
                if ds_req and not self._is_position_only_field(ds_req, datasets) and ds_req not in available_keys:
                    raise ValueError('所选显示场不在当前结果字段目录中。')
        # Array/BLAS initialization is needed for a real frame, not for local
        # service startup, capabilities, job metadata or a geometry-only chat.
        import numpy as np
        limits = client.protocol()['limits']
        if binary:
            cap_entities = BINARY_POINT_BUDGET
            cap_bytes = BINARY_BYTE_BUDGET
            accepted_formats = [
                dict(id='mpm.point-cloud.binary', version='1.0.0'),
                dict(id='mpm.point-cloud.json', version='1.0.0'),
            ]
        else:
            cap_entities = DISPLAY_POINT_BUDGET
            cap_bytes = DISPLAY_BYTE_BUDGET
            accepted_formats = [dict(id='mpm.point-cloud.json', version='1.0.0')]
        eff_limit = min(limit, cap_entities) if limit else cap_entities
        server_max_entities = limits.get(
            'max_binary_preview_entities' if binary else 'max_preview_entities',
            limits.get('max_preview_entities', cap_entities),
        )
        budget_entities = min(eff_limit, server_max_entities)
        if len(selected) > budget_entities:
            raise ValueError('显示粒子预算不足以覆盖所选材料，请选择单个材料。')
        displays = []
        selected_field = norm_field
        remaining_entities = budget_entities
        server_max_bytes = limits.get(
            'max_binary_preview_bytes' if binary else 'max_preview_bytes',
            limits.get('max_preview_bytes', cap_bytes),
        )
        remaining_bytes = min(cap_bytes, server_max_bytes)
        for ordinal, (dataset, sample) in enumerate(selected):
            ds_field = self._resolve_dataset_requested_field(dataset, selected_field, norm_pf)
            allowed = set(sample['field_ids'])
            if unified and ds_field is None:
                allowed.intersection_update(f['id'] for f in dataset['fields'] if default_result_field(dataset['id'], f))
            if self._is_position_only_field(ds_field, datasets):
                wanted = []
            else:
                wanted = [item for item in self._fields(dataset, unified=unified) if item['public_field_id'] in allowed
                          and (ds_field is None or item['key'] == ds_field)]
            entity_budget = max(1, remaining_entities // (len(selected) - ordinal))
            byte_budget = max(1, remaining_bytes // (len(selected) - ordinal))
            preview = client.preview(identity, dict(dataset_id=dataset['id'], sample_id=sample['id'],
                field_ids=list(dict.fromkeys(item['public_field_id'] for item in wanted)),
                accepted_formats=accepted_formats,
                budget=dict(max_entities=entity_budget, max_bytes=byte_budget),
                required_features=[]))
            rep = preview['representation']
            reference = rep['artifact']
            content = client.artifact_content(reference['artifact_id'], reference['sha256'])
            if len(content) > byte_budget or len(content) != preview['size_bytes']:
                raise ValueError('公共预览超过请求的字节预算或大小与清单不一致。')
            if rep.get('format_id') == 'mpm.point-cloud.binary' or content[:4] == b'PCBF':
                pcbf_header, pcbf_arrays = unpack_pcbf_v1(content)
                positions = np.ascontiguousarray(pcbf_arrays['positions'], dtype='<f4').reshape((-1, 3))
                if 'entity_ids' in pcbf_arrays:
                    ids = np.asarray(pcbf_arrays['entity_ids'], dtype=np.int64).ravel()
                elif 'particle_ids' in pcbf_arrays:
                    ids = np.asarray(pcbf_arrays['particle_ids'], dtype=np.int64).ravel()
                else:
                    ids = np.arange(len(positions), dtype=np.int64)
                raw_fields = pcbf_arrays
                raw_ranges = pcbf_header.get('ranges') or {}
            else:
                cloud = json.loads(content.decode('utf-8'))
                positions = np.asarray(cloud['positions'], dtype='<f4').reshape((-1, 3))
                ids = np.asarray(cloud['entity_ids'], dtype=np.int64)
                raw_fields = cloud['fields']
                raw_ranges = cloud.get('ranges') or {}
            if len(positions) != len(ids):
                raise ValueError('公共预览坐标和实体编号不一致。')
            if len(ids) > entity_budget or preview['size_bytes'] > byte_budget:
                raise ValueError('公共预览超过请求的显示粒子预算。')
            remaining_entities -= len(ids)
            remaining_bytes -= preview['size_bytes']
            values, ranges = {}, {}
            for item in wanted:
                key, public = item['key'], item['public_field_id']
                if public not in raw_fields:
                    continue
                array = np.asarray(raw_fields[public], dtype='<f4')
                extent = raw_ranges.get(public)
                if 'component' in item:
                    component = item['component']
                    array = array.reshape((len(ids), -1))[:, component] if len(ids) else np.empty(0, dtype='<f4')
                    extent = {'min': np.asarray(extent['min']).flat[component],
                              'max': np.asarray(extent['max']).flat[component]} if extent else None
                elif item.get('magnitude'):
                    array = np.linalg.norm(array, axis=1).astype('<f4') if len(ids) else np.empty(0, dtype='<f4')
                    # Component extrema do not determine a vector norm range.
                    extent = None
                if array.shape != (len(ids),):
                    raise ValueError('公共预览字段维度不一致。')
                values[key] = array
                if extent is not None:
                    ranges[key] = [float(extent['min']), float(extent['max'])]
                elif np.isfinite(array).any():
                    ranges[key] = [float(np.nanmin(array)), float(np.nanmax(array))]
            displays.append(dict(dataset=dataset['id'], sample=sample['id'], topology=sample.get('topology_revision'),
                positions=positions, ids=ids, values=values, ranges=ranges, source_count=preview['source_count'], reduction=preview['reduction']))
        positions = np.concatenate([display['positions'] for display in displays]) if displays else np.empty((0, 3), dtype='<f4')
        # Material-specific fields stay selectable. NaN marks an absent field in
        # the binary display copy; it must never become a fabricated zero value.
        keys = set().union(*(set(display['values']) for display in displays))
        values = {key: np.concatenate([display['values'].get(key, np.full(len(display['ids']), np.nan, dtype='<f4'))
                  for display in displays]).astype('<f4') for key in sorted(keys)}
        ranges = {}
        for key in keys:
            extents = [display['ranges'][key] for display in displays if key in display['ranges']]
            if extents:
                ranges[key] = [min(extent[0] for extent in extents), max(extent[1] for extent in extents)]
        counts = [display['source_count'] for display in displays]
        total = sum(counts) if all(count is not None for count in counts) else None
        bounds = [positions.min(axis=0).tolist(), positions.max(axis=0).tolist()] if len(positions) else None
        coordinate = dict(coordinates[index])
        time_names = {axis['id'] for dataset, _ in selected for axis in dataset['axes'] if axis['kind'] == 'time' and axis['unit'] == 's'}
        time_values = [coordinate[name] for name in time_names if name in coordinate]
        header = dict(version=1, count=len(positions), total_points=total, bounding_box=bounds,
            frame_index=index, fields=list(values), field_ranges=ranges, sampled=total is None or total != len(positions),
            sampling='public-protocol-preview', coordinates=coordinate,
            field_ranges_scope='full' if all(display['reduction'].get('range_scope') == 'full' for display in displays) else 'preview',
            bounding_box_scope='preview')
        if any(item.get('magnitude') for dataset, _ in selected for item in self._fields(dataset)
               if item['key'] in values):
            header['field_ranges_scope'] = 'preview'
        all_candidates_at_coord: list[tuple[dict, dict]] | None = None

        def _candidates_for_coord() -> list[tuple[dict, dict]]:
            nonlocal all_candidates_at_coord
            if all_candidates_at_coord is None:
                if phase == 'all':
                    all_candidates_at_coord = list(selected)
                else:
                    all_candidates_at_coord = [
                        (dataset, sample)
                        for dataset in self._datasets(manifest, 'all')
                        for sample in self.samples(client, dataset)
                        if tuple(sorted(sample['coordinates'].items())) == coordinates[index]
                    ]
            return all_candidates_at_coord

        try:
            bodies = self._rigid_geometry(client, manifest)
            if bodies:
                # Pose assets include all body identities. Select a saved sample at
                # the same coordinate, preferring the solid material representation.
                candidates = sorted(_candidates_for_coord(), key=lambda pair: (pair[0]['id'] != 'rigid_surface', pair[0]['id'] != 'solid'))
                source = next((sample for _, sample in candidates if any(
                    r.get('format_id') in ('mpm.native.npz', 'mpm.unified.snapshot.npz') for r in sample.get('representations', []))), None)
                if source is None:
                    raise ValueError('This frame has no public rigid pose asset.')
                reference = next(r['artifact'] for r in source['representations'] if r.get('format_id') in ('mpm.native.npz', 'mpm.unified.snapshot.npz'))
                key = (identity, manifest['revision'], source['id'], reference['artifact_id'], reference['sha256'],
                       json.dumps(source['coordinates'], sort_keys=True))
                with self.lock:
                    poses = self.rigid_pose_cache.get(key)
                if poses is None:
                    from . import rigid_display
                    poses = rigid_display.poses(client, source, bodies)
                    with self.lock:
                        self.rigid_pose_cache[key] = poses
                        if len(self.rigid_pose_cache) > 64:
                            self.rigid_pose_cache.pop(next(iter(self.rigid_pose_cache)))
                header['rigid_poses'] = poses
        except (ValueError, KeyError, TypeError, OSError, EOFError, BadZipFile, ImportError, SolverIntegrationError) as error:
            header['rigid_poses'] = []
            header['rigid_diagnostic'] = str(error)

        if include_grid:
            frame_domain, grid_edges_f32 = self._resolve_frame_octree_domain(
                identity, client, manifest, _candidates_for_coord(), workspace=workspace
            )
            grid_edges_floats = int(grid_edges_f32.size)
        else:
            frame_domain = self._lightweight_frame_domain(identity, client, manifest, workspace=workspace)
            grid_edges_f32 = np.empty(0, dtype='<f4')
            grid_edges_floats = 0
        header['grid_edges_floats'] = grid_edges_floats
        if frame_domain is not None:
            _strip_inline_edges_from_domain(frame_domain)
            header['computational_domain'] = frame_domain

        if len(time_values) == 1:
            header.update(time=time_values[0], time_unit='s')
        source_ids, offset = [], 0
        for display in displays:
            display['entity_id_offset'] = offset
            source_ids.append(display['ids'] + offset)
            offset += int(display['ids'].max()) + 1 if len(display['ids']) else 0
        header['source_entity_sets'] = [{key: display[key] for key in (
            'dataset', 'sample', 'topology', 'reduction', 'entity_id_offset')} for display in displays]
        ids = np.concatenate(source_ids) if source_ids else np.empty(0, dtype=np.int64)
        if len(ids) and (ids.min() < 0 or ids.max() > np.iinfo(np.uint32).max):
            raise ValueError('此结果实体编号超出旧显示格式，请使用原生公共结果视图。')
        if not binary:
            json_header = dict(header)
            if isinstance(json_header.get('computational_domain'), dict):
                dom_json = deepcopy(json_header['computational_domain'])
                _strip_inline_edges_from_domain(dom_json)
                json_header['computational_domain'] = dom_json
            return dict(json_header, points=[dict(particle_id=int(ids[row]), position=positions[row].tolist(),
                **{key: float(array[row]) for key, array in values.items() if np.isfinite(array[row])}) for row in range(len(positions))])
        encoded = json.dumps(header, ensure_ascii=False, allow_nan=False).encode('utf-8')
        if len(encoded) > 60000 and isinstance(header.get('computational_domain'), dict):
            slim_dom = deepcopy(header['computational_domain'])
            if isinstance(slim_dom.get('grid'), dict):
                slim_dom['grid'].pop('axes_m', None)
            slim_dom.pop('boundary_ports', None)
            header['computational_domain'] = slim_dom
            encoded = json.dumps(header, ensure_ascii=False, allow_nan=False).encode('utf-8')
        encoded += b' ' * (-len(encoded) % 4)
        edge_bytes = grid_edges_f32.tobytes() if grid_edges_floats > 0 else b''
        return (
            b'MPM1'
            + struct.pack('<I', len(encoded))
            + encoded
            + positions.tobytes()
            + ids.astype('<u4').tobytes()
            + b''.join(array.tobytes() for array in values.values())
            + edge_bytes
        )
