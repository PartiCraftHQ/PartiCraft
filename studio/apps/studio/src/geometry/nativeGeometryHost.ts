import { app, ipcMain, type BrowserWindow, type IpcMainInvokeEvent } from 'electron';
import fs from 'node:fs';
import path from 'node:path';
import { createHash, randomUUID } from 'node:crypto';
import { execFile } from 'node:child_process';
import { dataRoot, pythonPath, runtimeRoot } from '../tianix/bootstrap';
import type {
  NativeGeometryAppearance,
  NativeGeometryCommand,
  NativeGeometryPublication,
  NativeGeometryState,
  NativeHostReason,
} from './types';
import {
  createNativeGeometryPublicationReader,
  projectNativeGeometryPublication,
} from './nativeGeometryState';
import {
  nativeEngineIdentityStatus,
  verifyNativeEngineIdentity,
  closeNativeEngineObservers,
} from './nativeProcessIdentity';

import { shutdownNativeEngine, type NativeShutdownTarget } from './nativeShutdown';
import { canRetryNativeHost } from './nativeHostRecovery';
import { requestProjectControl } from './projectTaskControl';
import { projectNativeTaskFacts } from './nativeTaskFacts';
import { readResourceHealth } from './resourceHealth';

type Bounds = { x: number; y: number; width: number; height: number };
type Ownership = {
  directory: string;
  base: string;
  parent: string;
  minimized?: boolean;
  visible?: boolean;
};
type HostResult = { ok: boolean; summary?: string; reason?: NativeHostReason };

const hostFailure = (code: string, message: string, details?: unknown): HostResult => {
  const reason = { code, message, retryable: canRetryNativeHost(code) };
  console.warn('[native-host]', { reason, details });
  return { ok: false, summary: `${message} [${code}]`, reason };
};

const write = (target: string, value: unknown, isCurrent: () => boolean = () => true) => {
  if (!isCurrent()) return undefined;
  fs.mkdirSync(path.dirname(target), { recursive: true });
  const temporary = `${target}.${randomUUID()}.tmp`;
  fs.writeFileSync(temporary, JSON.stringify(value));
  if (!isCurrent()) {
    fs.rmSync(temporary, { force: true });
    return undefined;
  }
  try {
    fs.renameSync(temporary, target);
  } catch (original) {
    const transient = (error: unknown) =>
      ['EPERM', 'EBUSY', 'EACCES'].includes((error as { code?: string }).code ?? '');
    if (!transient(original)) {
      fs.rmSync(temporary, { force: true });
      throw original;
    }
    return (async () => {
      try {
        for (let attempt = 1; attempt <= 5; attempt++) {
          await new Promise((accept) => setTimeout(accept, 15 * attempt));
          if (!isCurrent()) return;
          try {
            fs.renameSync(temporary, target);
            return;
          } catch (error) {
            if (!transient(error)) throw error;
          }
        }
        throw original;
      } finally {
        fs.rmSync(temporary, { force: true });
      }
    })();
  }
  return undefined;
};

const read = (target: string, fallback: unknown = null): any => {
  try {
    return JSON.parse(fs.readFileSync(target, 'utf8'));
  } catch (error) {
    if ((error as { code?: string }).code === 'ENOENT' || error instanceof SyntaxError)
      return fallback;
    throw error;
  }
};

type DeferredHeader = { schema: string; state: string; id: string; directory: string };
const deferredHeaders = new Map<string, { stamp: string; value: DeferredHeader | null }>();
const deferredPublication = (base: string): DeferredHeader | null => {
  const file = path.join(base, 'pending-publication.json');
  try {
    const info = fs.statSync(file);
    const stamp = `${info.ino}:${info.size}:${info.mtimeMs}:${info.ctimeMs}`;
    const cached = deferredHeaders.get(base);
    if (cached?.stamp === stamp) return cached.value;
    const record = read(file);
    const value =
      record &&
      ['schema', 'state', 'id', 'directory'].every((key) => typeof record[key] === 'string')
        ? { schema: record.schema, state: record.state, id: record.id, directory: record.directory }
        : null;
    deferredHeaders.set(base, { stamp, value });
    while (deferredHeaders.size > 128) deferredHeaders.delete(deferredHeaders.keys().next().value!);
    return value;
  } catch (error) {
    if ((error as { code?: string }).code !== 'ENOENT') throw error;
    deferredHeaders.delete(base);
    return null;
  }
};

const stateRoot = (directory: string, selectedProvider?: string) => {
  const provider =
    selectedProvider ??
    read(path.join(directory, '.particraft/geometry/current.json'))?.provider ??
    'native';
  if (typeof provider !== 'string' || !provider) throw new Error('原生工具记录无效。');
  const name = provider.replace(/[^a-zA-Z0-9_-]/g, '_').slice(0, 60);
  const digest = createHash('sha256').update(provider).digest('hex').slice(0, 8);
  return path.join(directory, '.particraft/geometry/providers', `${name}-${digest}`);
};

const sharedRuntimeBase = (
  engine: { runtime_id?: unknown; runtime_base?: unknown } | null | undefined
): string | null => {
  if (
    typeof engine?.runtime_id !== 'string' ||
    !engine.runtime_id ||
    typeof engine.runtime_base !== 'string' ||
    !path.isAbsolute(engine.runtime_base)
  )
    return null;
  const base = path.resolve(engine.runtime_base);
  const allowed = path.resolve(dataRoot, 'native-geometry');
  return /^native-[0-9a-f]{16}$/.test(path.relative(allowed, base)) ? base : null;
};

const engineState = (base: string) => {
  let engine = read(path.join(base, 'engine.json'));
  if (!engine) return null;
  const deferred = deferredPublication(base);
  if (
    deferred?.schema === 'particraft-deferred-native-publication/v1' &&
    deferred.state === 'pending' &&
    stateRoot(path.resolve(deferred.directory), engine.provider) === path.resolve(base)
  ) {
    engine = { ...engine, publication_pending: true, deferred_publication_id: deferred.id };
  } else {
    engine = { ...engine };
    delete engine.publication_pending;
    delete engine.deferred_publication_id;
  }
  if (
    engine.status === 'error' &&
    engine.launch_failed === true &&
    engine.pid === 0 &&
    typeof engine.error === 'string' &&
    engine.error.includes('原生视图进程已达到当前内存档位上限')
  ) {
    // Migrate only the older, exact capacity refusal. Module/Qt failures keep
    // their diagnosis and still require an explicit user retry.
    return {
      ...engine,
      provider: engine.provider,
      pid: 0,
      status: 'waiting',
      capacity_wait: true,
      retry_after_seconds: 5,
    };
  }
  // A launch rejected before a native PID exists still has a durable diagnosis.
  if (engine.status === 'error' && engine.launch_failed === true && engine.pid === 0) return engine;
  if (engine.status === 'waiting' && engine.capacity_wait === true && engine.pid === 0)
    return engine;
  const shared = sharedRuntimeBase(engine);
  if (engine.runtime_base && !shared)
    return { ...engine, status: 'unknown', health_error: '原生工具的共享运行目录无法校验。' };
  const runtime = shared ? read(path.join(shared, 'engine.json')) : null;
  if (
    shared &&
    runtime &&
    (runtime.runtime_id !== engine.runtime_id || runtime.provider !== engine.provider)
  )
    // Rebind this context through the SDK's shared launch lock. A live PID in
    // an old project receipt does not prove that it owns the current runtime.
    return { ...engine, status: 'stopped' };
  if (shared && !runtime)
    return { ...engine, status: 'unknown', health_error: '暂时无法核对原生工具的共享运行状态。' };
  if (runtime?.runtime_id === engine.runtime_id && runtime?.provider === engine.provider) {
    // Per-project model/task/reference files remain authoritative. Only the
    // physical application's current state is shared across project contexts.
    engine = { ...engine };
    for (const key of [
      'pid',
      'status',
      'native_window',
      'host_window',
      'hosting_mode',
      'started_at',
      'process_identity',
      'active_directory',
      'context_generation',
    ]) {
      if (Object.hasOwn(runtime, key)) engine[key] = runtime[key];
    }
    if (typeof runtime.error === 'string') engine.error = runtime.error;
    else delete engine.error;
  }
  if (engine.status === 'starting') {
    let diagnostic = '';
    try {
      const descriptor = fs.openSync(path.join(shared ?? base, 'engine.log'), 'r');
      try {
        const size = fs.fstatSync(descriptor).size;
        const offset = Math.max(Number(engine.log_offset) || 0, size - 8192);
        const tail = Buffer.alloc(Math.min(8192, Math.max(0, size - offset)));
        fs.readSync(descriptor, tail, 0, tail.length, offset);
        diagnostic = tail.toString('utf8');
      } finally {
        fs.closeSync(descriptor);
      }
    } catch (error) {
      if (!['ENOENT', 'EACCES', 'EPERM'].includes((error as { code?: string }).code ?? ''))
        throw error;
    }
    const failed =
      diagnostic.includes('Could not find the Qt platform plugin') ||
      diagnostic.includes('no Qt platform plugin could be initialized') ||
      (diagnostic.includes('No modules found') && diagnostic.includes('native-paths'));
    const expired =
      Number.isFinite(engine.started_at) && Date.now() / 1000 - engine.started_at >= 30;
    if (failed)
      return {
        ...engine,
        status: 'error',
        error: '原生引擎启动失败：原生模块或 Qt 窗口插件未能加载。请检查运行环境后重试。',
      };
    if (expired) {
      engine.startup_wait_seconds = Math.max(0, Math.floor(Date.now() / 1000 - engine.started_at));
      engine.startup_message = '原生引擎仍在初始化或恢复已保存模型，排队任务会在就绪后执行。';
    }
  }
  if (engine.pid === 0 && engine.status === 'stopped') return engine;
  if (!Number.isInteger(engine.pid) || engine.pid <= 0)
    return { ...engine, status: 'unknown', health_error: '无法核对原生工具的运行状态。' };
  const identity = nativeEngineIdentityStatus(engine);
  if (identity === 'stopped') return { ...engine, status: 'stopped' };
  if (identity === 'pending')
    return { ...engine, status: 'checking', health_error: '正在核对原生工具的运行进程。' };
  if (identity === 'unknown')
    return {
      ...engine,
      status: 'unknown',
      health_error: '暂时无法核对原生工具的运行进程，未复用旧窗口。',
    };
  return engine;
};

const runtimeIdentity = (owner: Ownership): string | undefined => {
  const engine = engineState(owner.base);
  return sharedRuntimeBase(engine) ? `${engine.provider}:${engine.runtime_id}` : undefined;
};

const sameRuntime = (first: Ownership, second: Ownership): boolean => {
  const identity = runtimeIdentity(first);
  if (!identity || identity !== runtimeIdentity(second)) return false;
  const firstEngine = engineState(first.base);
  const secondEngine = engineState(second.base);
  return (
    firstEngine.pid === secondEngine.pid &&
    String(firstEngine.native_window ?? '') === String(secondEngine.native_window ?? '')
  );
};

async function writeHostControl(
  owner: Ownership,
  request: Record<string, unknown>,
  isCurrent: () => boolean = () => true
) {
  await write(path.join(owner.base, 'host.json'), request, isCurrent);
  if (!isCurrent()) return;
  const engine = engineState(owner.base);
  // An unavailable panel emits a no-op hide while its explicit reload is
  // pending. Preserve that reload instead of replacing the shared request.
  if (engine?.status === 'error' && !request.quit) return;
  const runtime =
    !engine?.health_error && engine?.status !== 'stopped' ? sharedRuntimeBase(engine) : null;
  if (runtime && engine?.publication_pending && !request.quit) {
    const control = read(path.join(runtime, 'control.json'));
    if (control?.reload && control.restore_deferred === engine.deferred_publication_id) return;
  }
  if (runtime)
    await write(
      path.join(runtime, 'control.json'),
      { ...request, directory: owner.directory },
      isCurrent
    );
}

const validateBounds = (bounds: Bounds | null) => {
  if (bounds === null) return;
  if (
    typeof bounds !== 'object' ||
    Array.isArray(bounds) ||
    !['x', 'y', 'width', 'height'].every((key) => Number.isFinite(bounds[key as keyof Bounds])) ||
    bounds.width <= 0 ||
    bounds.height <= 0
  )
    throw new Error('模型视图尺寸无效。');
};

const normalizeAppearance = (
  value?: NativeGeometryAppearance
): NativeGeometryAppearance | undefined => {
  if (value === undefined) return undefined;
  const keys = ['background', 'surface', 'text', 'muted', 'border', 'accent'] as const;
  if (
    !value ||
    typeof value !== 'object' ||
    Array.isArray(value) ||
    !['light', 'dark'].includes(value.theme) ||
    keys.some((key) => typeof value[key] !== 'string' || !/^#[0-9a-f]{6}$/i.test(value[key]))
  )
    throw new Error('模型界面主题无效。');
  // Copy only color values: arbitrary Qt styles/control fields cannot enter the
  // native hosting request through a renderer-supplied object.
  return {
    theme: value.theme,
    ...Object.fromEntries(keys.map((key) => [key, value[key].toLowerCase()])),
  } as NativeGeometryAppearance;
};

async function requestHost(
  owner: Ownership,
  bounds: Bounds | null,
  isCurrent: () => boolean = () => true,
  appearance?: NativeGeometryAppearance
): Promise<HostResult> {
  if (!isCurrent()) return hostFailure('superseded', '视图已切换，忽略之前的窗口调整。');
  const candidate = engineState(owner.base);
  if (candidate?.status === 'checking') await verifyNativeEngineIdentity(candidate);
  if (!isCurrent()) return hostFailure('superseded', '视图已切换，忽略之前的窗口调整。');
  const requestId = randomUUID();
  const visible = bounds !== null;
  await writeHostControl(
    owner,
    {
      request_id: requestId,
      parent: owner.parent,
      visible,
      owner_visible: owner.visible,
      owner_minimized: owner.minimized,
      ...(owner.minimized ? { visibility_reason: 'owner_minimized' } : {}),
      ...(bounds ?? {}),
      ...(appearance ? { appearance } : {}),
    },
    isCurrent
  );
  if (!isCurrent()) return hostFailure('superseded', '视图已切换，忽略之前的窗口调整。');
  const engine = engineState(owner.base);
  if (engine?.health_error) return hostFailure('engine_unavailable', engine.health_error);
  if (engine?.status === 'error')
    return visible
      ? hostFailure('engine_error', '原生模型视图尚未恢复，请重试恢复。')
      : { ok: true };
  if (!engine || engine.status === 'stopped')
    return visible ? hostFailure('engine_stopped', '原生模型窗口尚未运行。') : { ok: true };
  if (!visible && nativeEngineIdentityStatus(engine) === 'verified') {
    const current = read(path.join(owner.directory, '.particraft/geometry/current.json'));
    const marker = read(path.join(owner.base, 'task-window-state.json'));
    if (
      marker?.active === true &&
      marker.hidden === true &&
      typeof engine.runtime_id === 'string' &&
      engine.runtime_id &&
      marker.runtime_id === engine.runtime_id &&
      marker.pid === engine.pid &&
      marker.directory === owner.directory &&
      engine.active_directory === owner.directory &&
      typeof marker.task_id === 'string' &&
      /^cad-[0-9a-f]{32}$/.test(marker.task_id) &&
      marker.task_id === current?.task_id
    ) {
      // The matching native GUI hid its owned surface before entering CAD.
      // The latest hide control is already durable. Waiting for the blocked
      // GUI to acknowledge that same hide would hold the next project hostage.
      return { ok: true };
    }
  }
  const waitStarted = Date.now();
  const coldStart = visible && engine.status === 'starting';
  const waitMs = coldStart ? 8000 : 3000;
  const end = waitStarted + waitMs;
  let pending: { reason: NativeHostReason; ack: unknown } | undefined;
  while (Date.now() < end) {
    if (!isCurrent() || read(path.join(owner.base, 'host.json'))?.request_id !== requestId)
      return hostFailure('superseded', '视图位置已更新，等待最新窗口回执。');
    const ack = read(path.join(owner.base, 'host-ack.json'));
    if (ack?.request_id === requestId) {
      const currentEngine = engineState(owner.base);
      if (
        visible &&
        sharedRuntimeBase(engine) &&
        (ack.runtime_id !== engine.runtime_id ||
          typeof ack.active_directory !== 'string' ||
          !path.isAbsolute(ack.active_directory) ||
          path.relative(owner.directory, path.resolve(ack.active_directory)) !== '' ||
          !Number.isInteger(ack.context_generation) ||
          currentEngine?.runtime_id !== ack.runtime_id ||
          currentEngine?.active_directory !== ack.active_directory ||
          currentEngine?.context_generation !== ack.context_generation)
      )
        return hostFailure('context_mismatch', '原生模型窗口尚未切换到当前项目。');
      // A hidden owner can become visible during first layout. Keep the same
      // request alive for its bounded wait; never show/restore the owner here.
      const reason = ack.reason;
      if (
        visible &&
        ack.hosted !== true &&
        typeof reason?.code === 'string' &&
        typeof reason.message === 'string'
      ) {
        if (
          [
            'owner_hidden',
            'owner_minimized',
            'window_not_ready',
            'context_switching',
            'background_conversation',
            'task_running',
            'native_not_visible',
          ].includes(reason.code)
        ) {
          pending = { reason, ack };
          await new Promise((accept) => setTimeout(accept, 50));
          continue;
        }
        return hostFailure(reason.code, reason.message, ack);
      }
      if (ack.error) return hostFailure('native_error', String(ack.error), ack);
      if (appearance && ack.appearance_error)
        return hostFailure(
          'appearance_error',
          '原生模型界面的外观尚未同步，请查看建模工具诊断。',
          ack
        );
      if (ack.visible !== visible)
        return hostFailure('visibility_mismatch', '原生模型窗口的显示状态尚未一致。', ack);
      if (!visible) return { ok: true };
      if (coldStart && currentEngine?.pid !== engine.pid)
        return hostFailure('engine_unavailable', '原生模型进程已更换。', { request_id: requestId });
      if (coldStart && currentEngine?.status === 'starting') {
        await new Promise((accept) => setTimeout(accept, 50));
        continue;
      }
      const windowEngine = coldStart ? currentEngine : engine;
      // Native GetParent/SetWindowPos must succeed before the bridge echoes the
      // request's DIP bounds. A file write alone is not rendering readiness.
      const boundsMatch = ['x', 'y', 'width', 'height'].every(
        (key) =>
          Number.isFinite(ack.bounds?.[key]) &&
          Math.abs(ack.bounds[key] - bounds![key as keyof Bounds]) <= 0.01
      );
      const validHandle = (value: unknown) =>
        /^\d+$/.test(String(value)) && BigInt(String(value)) > 0n;
      const chainMatch =
        (!coldStart || windowEngine?.status === 'ready') &&
        ack.hosting_mode === 'native-container' &&
        validHandle(ack.host_window) &&
        validHandle(ack.native_window) &&
        String(ack.native_parent) === String(ack.host_window) &&
        String(ack.host_parent) === owner.parent &&
        String(ack.native_window) === String(windowEngine?.native_window) &&
        String(ack.host_window) === String(windowEngine?.host_window);
      return ack.hosted === true && String(ack.parent) === owner.parent && boundsMatch && chainMatch
        ? { ok: true }
        : hostFailure('placement_mismatch', '原生模型窗口的位置尚未与界面一致。', ack);
    }
    await new Promise((accept) => setTimeout(accept, 50));
  }
  return pending
    ? hostFailure(pending.reason.code, pending.reason.message, pending.ack)
    : hostFailure('host_timeout', '原生模型窗口尚未确认显示，请检查建模工具的状态。', {
        request_id: requestId,
        pid: engine.pid,
        runtime_id: engine.runtime_id,
        initial_status: engine.status,
        wait_ms: waitMs,
        elapsed_ms: Date.now() - waitStarted,
      });
}

export function registerNativeGeometryHost(
  resolve: (directory: string) => unknown,
  authorizeWindow: (event: IpcMainInvokeEvent) => BrowserWindow,
  ensureSolver: () => Promise<void> = async () => {},
  lifecycle: {
    projectRoots?: () => readonly string[];
    resourceDirectories?: () => readonly string[];
    desktopOwner?: { instance: string; pid: number };
  } = {}
) {
  const owned = new Map<number, Map<string, Ownership>>();
  const active = new Map<number, Ownership>();
  const baseOwner = new Map<string, number>();
  const managed = new Map<string, Ownership>();
  const runtimeOwners = new Map<string, { windowId: number; owner: Ownership }>();
  const windowRequests = new Map<number, string>();
  const opening = new Map<string, Promise<HostResult & { error?: string; engine?: any }>>();
  const latestOpenProvider = new Map<string, string>();
  const engineeringWorkers = new Map<string, Promise<void>>();
  const refreshWorkers = new Map<string, Promise<void>>();
  const discreteRequests = new Map<string, string>();
  let quitting = false;
  let quitPublication: Promise<void> | undefined;
  const authorize = (directory: string) => {
    if (typeof directory !== 'string' || !resolve(directory))
      throw new Error('项目工作目录不可用。');
    return path.resolve(directory);
  };
  const resourceDirectory = (directory?: string) => {
    if (directory === undefined) return app.getPath('userData');
    if (typeof directory !== 'string' || !directory) throw new Error('项目工作目录不可用。');
    const candidate = path.resolve(directory);
    const identity = (value: string) =>
      process.platform === 'win32' ? value.toLowerCase() : value;
    if (
      lifecycle
        .resourceDirectories?.()
        .some((root) => identity(path.resolve(root)) === identity(candidate))
    )
      return candidate;
    return authorize(directory);
  };
  type RuntimeReceipt = {
    directory?: unknown;
    runtime_id?: unknown;
    pid?: unknown;
    status?: unknown;
    active_directory?: unknown;
  };
  const matchesRuntime = (
    value: RuntimeReceipt | null,
    root: string,
    engine: RuntimeReceipt | null
  ) =>
    Boolean(
      value &&
      engine &&
      typeof engine.runtime_id === 'string' &&
      engine.runtime_id &&
      value.directory === root &&
      value.runtime_id === engine.runtime_id &&
      value.pid === engine.pid &&
      engine.status === 'ready' &&
      (!engine.runtime_id || engine.active_directory === root)
    );
  const runEngineeringWorker = async (
    root: string,
    method: 'engineering_action' | 'engineering_refresh' | 'discrete_view',
    args: Record<string, unknown>,
    isCurrent?: () => boolean
  ) => {
    await ensureSolver();
    if (quitting) return;
    if (isCurrent && !isCurrent()) return;
    const env: Record<string, string | undefined> = {};
    const allowed = new Set([
      'PATH',
      'SYSTEMROOT',
      'WINDIR',
      'TEMP',
      'TMP',
      'USERPROFILE',
      'LOCALAPPDATA',
      'APPDATA',
      'PROGRAMDATA',
      'COMSPEC',
      'PATHEXT',
      'SYSTEMDRIVE',
      'HOMEDRIVE',
      'HOMEPATH',
      'NUMBER_OF_PROCESSORS',
      'PROCESSOR_ARCHITECTURE',
      'SOLVER_API_URL',
      'SOLVER_API_KEY',
    ]);
    for (const [name, value] of Object.entries(process.env))
      if (allowed.has(name.toUpperCase())) env[name] = value;
    Object.assign(env, {
      PARTICRAFT_RUNTIME_ROOT: runtimeRoot,
      TIANIX_DATA_DIR: dataRoot,
      PYTHONUTF8: '1',
      PYTHONIOENCODING: 'utf-8',
    });
    return new Promise<Record<string, unknown>>((accept, reject) => {
      const child = execFile(
        pythonPath,
        ['-I', '-m', 'tianix_solver_mcp.native_geometry'],
        { windowsHide: true, timeout: 90000, maxBuffer: 1024 * 1024, encoding: 'utf8', env },
        (error, stdout) => {
          if (error) return reject(error);
          try {
            accept(method === 'discrete_view' ? JSON.parse(stdout) : {});
          } catch (error) {
            reject(error);
          }
        }
      );
      child.stdin?.on('error', () => {});
      child.stdin?.end(
        Buffer.from(
          JSON.stringify({
            directory: root,
            method,
            args,
          }),
          'utf8'
        )
      );
    });
  };
  const dispatchEngineeringRequests = (
    root: string,
    base: string,
    engine: RuntimeReceipt | null
  ) => {
    if (!engine || engine.status !== 'ready') return;
    const folder = path.join(base, 'engineering-requests');
    let names: string[];
    try {
      names = fs.readdirSync(folder);
    } catch (error) {
      if ((error as { code?: string }).code === 'ENOENT') return;
      throw error;
    }
    for (const name of names) {
      if (
        !/^(?:[0-9a-f]{32}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.json$/i.test(
          name
        )
      )
        continue;
      const request = read(path.join(folder, name));
      const id = name.slice(0, -5);
      const resultPath = path.join(base, 'engineering-request-results', name);
      const key = `${root}\n${id}`;
      if (
        engineeringWorkers.has(key) ||
        fs.existsSync(resultPath) ||
        fs.existsSync(path.join(base, 'engineering-request-results', id + '.cancel.json')) ||
        request?.schema !== 'particraft-engineering-request/v1' ||
        request.request_id !== id ||
        request.status !== 'pending' ||
        !['show_result', 'read_result_original'].includes(request.action?.type) ||
        typeof request.action.job_id !== 'string' ||
        !matchesRuntime(request, root, engine)
      )
        continue;
      const worker = (async () => {
        try {
          // Starting the solver can outlive a conversation switch. The old
          // request must never reclaim the shared native surface afterwards.
          await runEngineeringWorker(root, 'engineering_action', { request_id: id }, () =>
            matchesRuntime(request, root, engineState(base))
          );
          if (matchesRuntime(request, root, engineState(base)) && !fs.existsSync(resultPath))
            throw new Error('结果准备进程已结束，但未返回可核对的显示回执。');
        } catch (error) {
          const previous = read(resultPath);
          if (!previous || previous.status === 'running')
            await write(resultPath, {
              request_id: id,
              status: 'failed',
              finished: true,
              pending: false,
              ok: false,
              summary: '结果视图未能打开，请在对话中查看诊断并重试。',
              error: error instanceof Error ? error.message : String(error),
              directory: root,
              runtime_id: request.runtime_id,
              pid: request.pid,
            });
        }
      })();
      engineeringWorkers.set(key, worker);
      // Keep completed identities until the native receipt is durable. Polling
      // must not turn a missing acknowledgement into repeated result requests.
      void worker.catch((error) => console.error('工程视图请求记录失败。', error));
    }
  };
  const refreshEngineeringJobs = (root: string) => {
    if (refreshWorkers.has(root)) return;
    const registry = read(path.join(root, '.solver-integration/state.json'));
    const jobs = Object.keys(registry?.jobs ?? {}).sort();
    if (!jobs.length) return;
    const target = path.join(root, '.particraft/engineering/status-refresh.json');
    const summary = read(target);
    const changed = JSON.stringify(summary?.registry_jobs) !== JSON.stringify(jobs);
    const due =
      Number(summary?.pending_count) > 0 &&
      Date.now() / 1000 - Number(summary?.checked_at ?? 0) > 3;
    if (!changed && !due) return;
    const worker = runEngineeringWorker(root, 'engineering_refresh', {})
      .then(() => undefined)
      .catch(async (error) => {
        await write(target, {
          checked_at: Date.now() / 1000,
          pending_count: jobs.length,
          registry_jobs: jobs,
          error: error instanceof Error ? error.message : String(error),
        });
      })
      .finally(() => refreshWorkers.delete(root));
    refreshWorkers.set(root, worker);
    void worker.catch((error) => console.error('工程计算状态记录失败。', error));
  };
  const currentRuntimeOwner = (owner: Ownership): Ownership => {
    const recorded = read(path.join(owner.base, 'engine.json'));
    const shared = sharedRuntimeBase(recorded);
    const physical = shared ? read(path.join(shared, 'engine.json')) : null;
    if (
      physical?.provider !== recorded?.provider ||
      typeof physical?.active_directory !== 'string' ||
      !path.isAbsolute(physical.active_directory)
    )
      return owner;
    try {
      const directory = authorize(physical.active_directory);
      const base = stateRoot(directory, physical.provider);
      if (engineState(base)?.runtime_id === physical.runtime_id)
        return { ...owner, directory, base };
    } catch {
      // A historical context must not authorize another project merely because
      // its path appears in a physical receipt. Keep the known managed owner.
    }
    return owner;
  };
  const quitTargets = (): NativeShutdownTarget[] => {
    const providers = new Map<string, NativeShutdownTarget>();
    const needsShutdown = (engine: ReturnType<typeof engineState>) =>
      engine &&
      engine.status !== 'stopped' &&
      !(engine.pid === 0 && (engine.launch_failed === true || engine.capacity_wait === true));
    for (const historical of managed.values()) {
      const owner = currentRuntimeOwner(historical);
      const engine = engineState(owner.base);
      if (!needsShutdown(engine)) continue;
      providers.set(engine.runtime_id || owner.base, { directory: owner.directory, engine });
    }
    // MCP imports can start a background native engine before any visible
    // geometry.open/host call. Inspect only this desktop's trusted projects,
    // requiring its per-launch owner token; never scan arbitrary OS processes.
    if (lifecycle.desktopOwner && lifecycle.projectRoots) {
      for (const raw of lifecycle.projectRoots()) {
        const directory = authorize(raw);
        const folder = path.join(directory, '.particraft/geometry/providers');
        let children: fs.Dirent[];
        try {
          children = fs.readdirSync(folder, { withFileTypes: true });
        } catch (error) {
          if ((error as { code?: string }).code === 'ENOENT') continue;
          throw error;
        }
        for (const child of children) {
          if (!child.isDirectory()) continue;
          const base = path.join(folder, child.name);
          const recorded = read(path.join(base, 'engine.json'));
          if (
            typeof recorded?.provider !== 'string' ||
            stateRoot(directory, recorded.provider) !== base
          )
            continue;
          const owner = recorded.desktop_owner;
          if (
            owner?.instance !== lifecycle.desktopOwner.instance ||
            owner?.pid !== lifecycle.desktopOwner.pid
          )
            continue;
          const engine = engineState(base);
          if (!needsShutdown(engine)) continue;
          providers.set(engine.runtime_id || base, { directory, engine });
        }
      }
    }
    return [...providers.values()];
  };
  const prepareQuit = (options: { save?: boolean } = {}): Promise<void> => {
    if (quitPublication) return quitPublication;
    quitting = true;
    windowRequests.clear();
    quitPublication = Promise.resolve()
      .then(() =>
        Promise.allSettled(
          quitTargets().map((target) => shutdownNativeEngine(target, options.save !== false))
        )
      )
      .then((results) => {
        const failed = results.filter(
          (result): result is PromiseRejectedResult => result.status === 'rejected'
        );
        if (failed.length)
          throw new AggregateError(
            failed.map((result) => result.reason),
            '原生模型退出尚未全部确认。'
          );
      })
      .catch((error) => {
        // A refused save or identity change is not permission to kill another
        // process. Keep the app available and allow an explicit discard retry.
        quitPublication = undefined;
        quitting = false;
        throw error;
      });
    return quitPublication;
  };
  const publications = createNativeGeometryPublicationReader();
  ipcMain.handle('geometry:taskFacts', async (event, directory: string) => {
    authorizeWindow(event);
    const root = authorize(directory);
    const currentPath = path.join(root, '.particraft/geometry/current.json');
    const current = (await publications.read(currentPath)).value;
    if (!current?.task_id) return null;
    if (typeof current.task_id !== 'string' || !/^cad-[0-9a-f]{32}$/.test(current.task_id))
      throw new Error('原生任务记录无效。');
    const base = stateRoot(root, current.provider);
    const [task, progress] = await Promise.all([
      publications.read(path.join(base, 'tasks', `${current.task_id}.json`)),
      publications.read(path.join(base, 'progress', `${current.task_id}.json`)),
    ]);
    authorizeWindow(event);
    authorize(directory);
    const latest = (await publications.read(currentPath)).value;
    if (latest?.task_id !== current.task_id || latest?.provider !== current.provider)
      throw new Error('原生任务已更新，请读取当前状态。');
    if (task.value?.task_id !== current.task_id) return null;
    return projectNativeTaskFacts(task.value, progress.value);
  });
  ipcMain.handle('geometry:cancelTasks', (event, directory, request) => {
    authorizeWindow(event);
    if (quitting) throw new Error('软件正在退出。');
    return requestProjectControl(authorize(directory), 'cancel_run', request);
  });
  ipcMain.handle('geometry:resources', (event, directory) => {
    authorizeWindow(event);
    return requestProjectControl(resourceDirectory(directory), 'resource_status');
  });
  ipcMain.handle('geometry:resourceHealth', async (event, directory?: string) => {
    authorizeWindow(event);
    const root = resourceDirectory(directory);
    const result = await readResourceHealth(root);
    authorizeWindow(event);
    if (resourceDirectory(directory) !== root) throw new Error('项目工作目录不可用。');
    return result;
  });
  ipcMain.handle(
    'geometry:state',
    (event, directory: string, known?: NativeGeometryPublication) => {
      authorizeWindow(event);
      const root = authorize(directory);
      const base = stateRoot(root);
      const engine = engineState(base);
      dispatchEngineeringRequests(root, base, engine);
      refreshEngineeringJobs(root);
      const current = read(path.join(root, '.particraft/geometry/current.json'));
      if (current?.task_id && !/^cad-[0-9a-f]{32}$/.test(current.task_id))
        throw new Error('原生任务记录无效。');
      return (async () => {
        const publication = await publications.publication(root, base, current?.task_id);
        // A delayed disk read cannot authorize a destroyed window or another
        // project/provider. The renderer separately guards conversation lifetime.
        authorizeWindow(event);
        authorize(directory);
        if (stateRoot(root) !== base) throw new Error('模型提供器已切换，请读取当前状态。');
        const latest = read(path.join(root, '.particraft/geometry/current.json'));
        if (latest?.task_id !== current?.task_id || latest?.provider !== current?.provider)
          throw new Error('模型任务已更新，请读取当前状态。');
        const currentEngine = engineState(base);
        if (
          currentEngine?.runtime_id !== engine?.runtime_id ||
          currentEngine?.pid !== engine?.pid ||
          currentEngine?.context_generation !== engine?.context_generation
        )
          throw new Error('原生运行上下文已更新，请读取当前状态。');
        const { values } = publication;
        let task = publication.task;
        if (
          task &&
          ['queued', 'running'].includes(task.status) &&
          currentEngine?.status === 'stopped'
        )
          task = { ...task, status: 'failed', error: '原生几何进程已停止；已保存文件仍保留。' };
        const progress = values.progress.value;
        if (
          task &&
          ['queued', 'running'].includes(task.status) &&
          progress?.task_id === task.task_id &&
          matchesRuntime(progress, root, currentEngine)
        ) {
          const phase = progress.phase;
          if (
            typeof phase === 'string' ||
            (phase && typeof phase === 'object' && typeof phase.label === 'string')
          )
            task = {
              ...task,
              phase,
              ...(Number.isFinite(task.started_at)
                ? {}
                : Number.isFinite(progress.started_at)
                  ? { started_at: progress.started_at }
                  : {}),
            };
        }
        return projectNativeGeometryPublication(
          {
            ok:
              currentEngine?.status !== 'error' && !['failed', 'cancelled'].includes(task?.status),
            summary:
              currentEngine?.status === 'error'
                ? currentEngine.error || '原生模型视图恢复失败，请重试恢复或在对话中查看诊断。'
                : currentEngine?.status === 'starting' && currentEngine.startup_message
                  ? currentEngine.startup_message
                  : task?.status === 'failed'
                    ? '原生建模失败，请查看具体诊断。'
                    : '已读取原生模型状态。',
            engine: currentEngine,
            task,
            task_window:
              task?.task_id &&
              values.task_window.value?.task_id === task.task_id &&
              matchesRuntime(values.task_window.value, root, currentEngine)
                ? values.task_window.value
                : null,
            document: values.document.value,
            references: values.references.value?.items ?? [],
            selected_references: values.selected_references.value?.items ?? [],
            workspace: matchesRuntime(values.workspace.value, root, currentEngine)
              ? values.workspace.value
              : null,
            engineering: values.engineering.value,
            integration_job_ids: Object.keys(values.registry.value?.jobs ?? {}),
          },
          publication.version,
          {
            document: values.document.version,
            engineering: values.engineering.version,
            references: values.references.version,
            selected_references: values.selected_references.version,
          },
          known
        );
      })();
    }
  );
  ipcMain.handle(
    'geometry:open',
    (
      event,
      directory: string,
      selectedProvider?: string,
      options?: { restartFailed?: boolean; restoreDeferred?: string }
    ) => {
      const window = authorizeWindow(event);
      if (quitting) throw new Error('软件正在退出，暂不打开新的模型视图。');
      const root = authorize(directory);
      const currentPath = path.join(root, '.particraft/geometry/current.json');
      const provider = selectedProvider ?? read(currentPath)?.provider ?? 'native';
      if (typeof provider !== 'string' || !provider) throw new Error('原生工具名称无效。');
      const base = stateRoot(root, provider);
      latestOpenProvider.set(root, provider);
      const chooseProvider = () => {
        if (latestOpenProvider.get(root) !== provider) return undefined;
        const current = read(currentPath);
        if (current?.provider !== provider) return write(currentPath, { provider });
        return undefined;
      };
      const handle = window.getNativeWindowHandle();
      const parent = (
        handle.length === 8 ? handle.readBigUInt64LE(0) : BigInt(handle.readUInt32LE(0))
      ).toString();
      const owner = { directory: root, base, parent };
      const history = owned.get(window.id) ?? new Map<string, Ownership>();
      history.set(base, owner);
      owned.set(window.id, history);
      managed.set(base, owner);
      let retryStopped = false;
      const restoreSaved = (engineValue: NonNullable<NativeGeometryState['engine']>) => {
        const pending = deferredPublication(base);
        if (pending?.state !== 'pending' || pending.id !== options?.restoreDeferred)
          return { ok: false, summary: '待恢复模型的版本已改变，请重新读取当前模型状态。' };
        const runtime = sharedRuntimeBase(engineValue) ?? base;
        const restore = write(path.join(runtime, 'control.json'), {
          directory: root,
          visible: false,
          reload: true,
          restore_deferred: pending.id,
          request_id: randomUUID(),
        });
        const result = {
          ok: true,
          summary: '正在恢复已保存模型的视图，未重新执行原任务。',
          engine: {
            ...engineValue,
            publication_pending: true,
            deferred_publication_id: pending.id,
          },
        };
        return restore ? restore.then(() => result) : result;
      };
      const openVerified = (): HostResult | Promise<HostResult> => {
        const existing = engineState(base);
        if (existing?.status === 'checking')
          return verifyNativeEngineIdentity(existing).then(() => {
            if (quitting) return { ok: false, summary: '软件正在退出，暂不打开新的模型视图。' };
            if (latestOpenProvider.get(root) !== provider)
              return { ok: false, summary: '已选择其他原生工具，忽略之前的打开请求。' };
            return openVerified();
          });
        if (existing?.health_error) return { ok: false, summary: existing.health_error };
        if (options?.restoreDeferred !== undefined) {
          if (
            !existing?.publication_pending ||
            options.restoreDeferred !== existing.deferred_publication_id
          )
            return { ok: false, summary: '待恢复模型的版本已改变，请重新读取当前模型状态。' };
          if (existing.pid > 0 && existing.status !== 'stopped') return restoreSaved(existing);
        }
        if (existing && !['stopped', 'error', 'waiting'].includes(existing.status)) {
          const selected = chooseProvider();
          const result = { ok: true, summary: '原生模型窗口已运行。', engine: existing };
          return selected ? selected.then(() => result) : result;
        }
        if (opening.has(base)) return opening.get(base)!;
        if (
          options?.restartFailed &&
          existing?.status === 'error' &&
          existing.pid > 0 &&
          !retryStopped
        ) {
          if (
            existing.runtime_scope !== 'project' ||
            typeof existing.runtime_directory !== 'string' ||
            path.resolve(existing.runtime_directory) !== root ||
            (existing.active_directory && path.resolve(existing.active_directory) !== root)
          )
            return { ok: false, summary: '该原生实例不属于本对话，未重启。请返回所属对话处理。' };
          const recorded = read(path.join(sharedRuntimeBase(existing) ?? base, 'engine.json'));
          const neverReady = recorded?.status === 'starting' && !recorded.native_window;
          // Pre-window startup has no editable CAD session to save. The
          // shutdown adapter may stop that exact verified incarnation.
          // Previously ready sessions still require confirmed save-and-quit.
          const restarting = shutdownNativeEngine(
            { directory: root, engine: existing },
            !neverReady
          )
            .then(() => {
              retryStopped = true;
              opening.delete(base);
              return openVerified();
            })
            .catch((error: unknown) => ({
              ok: false,
              summary: error instanceof Error ? error.message : String(error),
            }))
            .finally(() => {
              if (opening.get(base) === restarting) opening.delete(base);
            });
          opening.set(base, restarting);
          return restarting;
        }
        const launchFailure = async (diagnostic: string, capacityWait = false) => {
          const summary = capacityWait
            ? diagnostic
            : `原生引擎启动失败：${diagnostic.trim().slice(-1200) || '未收到有效启动回执。'}`;
          const current = engineState(base);
          // Do not overwrite a live process or a newer successful publication.
          if (!current || current.pid === 0 || current.status === 'stopped') {
            const failed = {
              provider,
              pid: 0,
              status: capacityWait ? 'waiting' : 'error',
              ...(capacityWait
                ? { capacity_wait: true, retry_after_seconds: 5 }
                : { launch_failed: true, error: summary }),
            };
            await write(path.join(base, 'engine.json'), failed);
            await chooseProvider();
            return { ok: false, summary, error: diagnostic, engine: failed };
          }
          return { ok: false, summary, error: diagnostic, engine: current };
        };
        const response = new Promise<HostResult & { error?: string; engine?: any }>((accept) => {
          const child = execFile(
            pythonPath,
            ['-I', '-m', 'tianix_solver_mcp.native_geometry'],
            {
              windowsHide: true,
              timeout: 30000,
              maxBuffer: 4 * 1024 * 1024,
              encoding: 'utf8',
              env: {
                ...process.env,
                PARTICRAFT_RUNTIME_ROOT: runtimeRoot,
                PARTICRAFT_GEOMETRY_REQUIRE_HOST: '1',
                PYTHONUTF8: '1',
                PYTHONIOENCODING: 'utf-8',
              },
            },
            async (error, stdout, stderr) => {
              if (error) {
                accept(await launchFailure(stderr?.trim() || error.message));
                return;
              }
              try {
                const result = JSON.parse(stdout.trim());
                if (result.ok === false) {
                  accept(
                    await launchFailure(
                      result.error || result.summary || '未收到有效启动回执。',
                      result.reason?.code === 'native_gui_capacity' &&
                        result.reason?.retryable === true
                    )
                  );
                  return;
                }
                if (
                  result.provider !== provider ||
                  !Number.isInteger(result.pid) ||
                  result.pid <= 0
                )
                  throw new Error('原生工具返回了不一致的启动记录。');
                if (options?.restoreDeferred) {
                  await chooseProvider();
                  accept(await restoreSaved(result));
                  return;
                }
                if (existing?.status === 'error' && existing.pid > 0 && !retryStopped) {
                  // The SDK asks the existing process to reload this context. Do
                  // not report the stale live HWND as a successful restoration.
                  if (result.pid !== existing.pid || result.runtime_id !== existing.runtime_id)
                    throw new Error('原生视图重绑没有保留原有运行进程。');
                  const deadline = Date.now() + 30000;
                  while (Date.now() < deadline) {
                    const current = engineState(base);
                    const advanced =
                      existing.context_generation === undefined ||
                      current?.context_generation > existing.context_generation;
                    if (
                      current?.status === 'ready' &&
                      advanced &&
                      (!current.runtime_id || current.active_directory === root)
                    ) {
                      await chooseProvider();
                      accept({ ok: true, summary: '原生模型视图已重新连接。', engine: current });
                      return;
                    }
                    if (
                      current?.health_error ||
                      current?.status === 'stopped' ||
                      (current?.status === 'error' && advanced)
                    ) {
                      accept({
                        ok: false,
                        summary: '原生模型视图恢复失败，已保存的模型仍保留。',
                        error: current?.error || current?.health_error,
                        engine: current,
                      });
                      return;
                    }
                    await new Promise((resolve) => setTimeout(resolve, 50));
                  }
                  accept({
                    ok: false,
                    summary: '原生模型视图尚未恢复，请查看诊断后重试。',
                    engine: engineState(base),
                  });
                  return;
                }
                await chooseProvider();
                accept({
                  ok: true,
                  summary: '原生模型窗口正在恢复，等待窗口显示确认。',
                  engine: result,
                });
              } catch (failure) {
                accept(await launchFailure(String(failure)));
              }
            }
          );
          child.stdin?.on('error', () => {});
          child.stdin?.end(
            Buffer.from(
              JSON.stringify({ directory: root, method: 'start', args: { provider } }),
              'utf8'
            )
          );
        }).finally(() => opening.delete(base));
        opening.set(base, response);
        return response;
      };
      return openVerified();
    }
  );
  ipcMain.handle('geometry:selectReferences', (event, directory: string, ids: string[]) => {
    authorizeWindow(event);
    const root = authorize(directory);
    if (!Array.isArray(ids) || ids.some((id) => typeof id !== 'string' || !id))
      throw new Error('引用选择无效。');
    const base = stateRoot(root);
    const authoritative = read(path.join(base, 'references.json'))?.items ?? [];
    if (deferredPublication(base)?.state === 'pending')
      return { ok: false, summary: '模型视图尚未恢复，请恢复当前已保存模型后重新选面。' };
    const wanted = [...new Set(ids)];
    const items = wanted.map((id) => {
      const reference = authoritative.find((item: any) => item.id === id);
      if (!reference) throw new Error('所选引用已不可用，请从模型中重新引用。');
      return reference;
    });
    const pending = write(path.join(base, 'selected-references.json'), { items });
    return pending ? pending.then(() => ({ ok: true })) : { ok: true };
  });
  ipcMain.handle(
    'geometry:host',
    async (
      event,
      directory: string,
      bounds: Bounds | null,
      appearance?: NativeGeometryAppearance
    ) => {
      const window = authorizeWindow(event);
      if (quitting) return { ok: true };
      const root = authorize(directory);
      validateBounds(bounds);
      const colors = normalizeAppearance(appearance);
      const zoom = event.sender.getZoomFactor();
      if (!Number.isFinite(zoom) || zoom <= 0) throw new Error('模型视图缩放无效。');
      const base = stateRoot(root);
      const handle = window.getNativeWindowHandle();
      const parent = (
        handle.length === 8 ? handle.readBigUInt64LE(0) : BigInt(handle.readUInt32LE(0))
      ).toString();
      const owner = {
        directory: root,
        base,
        parent,
        minimized: window.isMinimized?.() ?? false,
        visible: window.isVisible?.(),
      };
      const previous = active.get(window.id);
      const identity = runtimeIdentity(owner);
      const currentSurface = identity ? runtimeOwners.get(identity) : undefined;
      if (
        bounds &&
        currentSurface &&
        currentSurface.windowId !== window.id &&
        window.isFocused?.() === false
      )
        return hostFailure('background_conversation', '后台窗口保持原有视图，等待用户切换后连接。');
      if (bounds === null) {
        // A panel can unmount after the next chat has attached. Its late cleanup
        // must neither hide the new view nor reclaim this desktop's active slot.
        // Likewise, an old desktop must not hide a surface transferred elsewhere.
        if (
          (previous && previous.base !== base) ||
          (baseOwner.has(base) && baseOwner.get(base) !== window.id) ||
          (currentSurface &&
            (currentSurface.windowId !== window.id || currentSurface.owner.base !== base))
        )
          return { ok: true };
      }
      const token = randomUUID();
      windowRequests.set(window.id, token);
      const isCurrent = () =>
        !quitting &&
        windowRequests.get(window.id) === token &&
        (!identity ||
          (runtimeOwners.get(identity)?.windowId === window.id &&
            runtimeOwners.get(identity)?.owner.base === base));
      const history = owned.get(window.id) ?? new Map<string, Ownership>();
      history.set(base, owner);
      owned.set(window.id, history);
      managed.set(base, owner);
      baseOwner.set(base, window.id);
      if (identity) runtimeOwners.set(identity, { windowId: window.id, owner });
      // Publish the desired owner before awaiting the previous native receipt.
      // Otherwise a late old-panel hide can cancel a newer project attachment.
      if (bounds) active.set(window.id, owner);
      else active.delete(window.id);
      if (
        previous &&
        previous.base !== base &&
        baseOwner.get(previous.base) === window.id &&
        !sameRuntime(previous, owner)
      ) {
        const hidden = await requestHost(previous, null, isCurrent);
        if (!hidden.ok) return hidden;
      }
      if (!isCurrent()) return hostFailure('superseded', '视图位置已更新，等待最新窗口回执。');
      const scaled = bounds
        ? {
            x: bounds.x * zoom,
            y: bounds.y * zoom,
            width: bounds.width * zoom,
            height: bounds.height * zoom,
          }
        : null;
      return requestHost(owner, scaled, isCurrent, colors);
    }
  );
  ipcMain.handle('geometry:command', (event, directory: string, command: NativeGeometryCommand) => {
    authorizeWindow(event);
    if (quitting) throw new Error('软件正在退出，暂不操作模型视图。');
    const root = authorize(directory);
    if (
      !command ||
      ![
        'reference',
        'show_all',
        'hide_selected_faces',
        'show_hidden_faces',
        'fit',
        'refresh_view',
        'workspace_mode',
        'open_job_result',
        'open_discrete_view',
      ].includes(command.action)
    )
      throw new Error('模型操作无效。');
    if (
      command.action === 'workspace_mode' &&
      (!['pre', 'post'].includes(command.mode) ||
        typeof command.request_id !== 'string' ||
        !/^[0-9a-f-]{36}$/i.test(command.request_id))
    )
      throw new Error('工作区切换请求无效。');
    const base = stateRoot(root);
    if (command.action === 'open_discrete_view') {
      if (!/^(validation|task)-[a-zA-Z0-9_-]{1,125}$/.test(command.identity) ||
          !['grid', 'particles'].includes(command.layer))
        throw new Error('无效的网格或粒子链接。');
      const engine = engineState(base);
      if (!engine?.runtime_id || engine.status !== 'ready' || engine.active_directory !== root)
        throw new Error('当前工程视图尚未连接，请稍后重试。');
      const requestId = randomUUID();
      discreteRequests.set(root, requestId);
      return runEngineeringWorker(root, 'discrete_view', { identity: command.identity, layer: command.layer },
        () => discreteRequests.get(root) === requestId)
        .then(async (result) => {
          if (discreteRequests.get(root) !== requestId) return { ok: false };
          if (result?.ok !== true || typeof result.manifest_path !== 'string')
            throw new Error(String(result?.summary || '无法准备离散预览。'));
          const current = engineState(base);
          if (quitting || current?.runtime_id !== engine.runtime_id || current?.active_directory !== root)
            throw new Error('当前工程视图已切换。');
          await write(path.join(base, 'commands', `${requestId}.json`), {
            action: 'load_discretization',
            request_id: requestId,
            manifest_path: result.manifest_path,
            layers: { grid: command.layer === 'grid', particles: command.layer === 'particles' },
            isolate_layer: command.layer,
          });
          return { ok: true };
        })
        .finally(() => {
          if (discreteRequests.get(root) === requestId) discreteRequests.delete(root);
        });
    }
    if (command.action === 'open_job_result' && !/^job-[a-f0-9]+$/.test(command.job_id))
      throw new Error('作业引用无效。');
    const enqueue = () => {
      const pending = write(path.join(base, 'commands', `${randomUUID()}.json`), {
        action: command.action,
        ...(command.action === 'workspace_mode'
          ? {
              mode: command.mode,
              request_id: command.request_id,
            }
          : command.action === 'open_job_result'
            ? { job_id: command.job_id }
            : {}),
      });
      return pending ? pending.then(() => ({ ok: true })) : { ok: true };
    };
    if (command.action === 'open_job_result' || command.action === 'workspace_mode') {
      const engine = engineState(base);
      if (!engine?.runtime_id || engine.status !== 'ready' || engine.active_directory !== root)
        throw new Error('当前工程视图尚未连接，请稍后重试。');
      if (command.action === 'open_job_result') return enqueue();
      const pending = write(path.join(base, 'engineering-navigation.json'), {
        request_id: command.request_id,
        directory: root,
        runtime_id: engine.runtime_id,
        pid: engine.pid,
      });
      return pending ? pending.then(enqueue) : enqueue();
    }
    return enqueue();
  });
  app.on('browser-window-created', (_event, window) => {
    window.on('closed', () => {
      windowRequests.delete(window.id);
      for (const owner of owned.get(window.id)?.values() ?? []) {
        if (baseOwner.get(owner.base) !== window.id) continue;
        const identity = runtimeIdentity(owner);
        const surface = identity ? runtimeOwners.get(identity) : undefined;
        if (surface && (surface.windowId !== window.id || surface.owner.base !== owner.base))
          continue;
        const quitRecorded = read(path.join(owner.base, 'host.json'))?.quit === true;
        const isCurrent = () => {
          const latest = identity ? runtimeOwners.get(identity) : undefined;
          return (
            !quitting &&
            (!baseOwner.has(owner.base) || baseOwner.get(owner.base) === window.id) &&
            (!latest || (latest.windowId === window.id && latest.owner.base === owner.base))
          );
        };
        void writeHostControl(
          owner,
          {
            request_id: randomUUID(),
            parent: owner.parent,
            visible: false,
            ...(quitRecorded ? { quit: true } : {}),
          },
          isCurrent
        ).catch((error) => console.error('原生模型窗口关闭记录失败。', error));
        baseOwner.delete(owner.base);
        if (identity) runtimeOwners.delete(identity);
      }
      owned.delete(window.id);
      active.delete(window.id);
    });
  });
  app.on('before-quit', (event) => {
    // Fallback only: main awaits prepareQuit() before its final app.quit().
    // This event callback cannot ensure asynchronous writes finish before exit.
    globalThis.queueMicrotask(() => {
      if (event?.defaultPrevented) return;
      void prepareQuit().catch((error) => console.error('原生模型窗口保存退出记录失败。', error));
    });
  });
  app.on('will-quit', () => closeNativeEngineObservers());
  return { prepareQuit, hasManagedEngines: () => quitTargets().length > 0 };
}
