import { spawn, type ChildProcess } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import type { JobBackend } from '../jobs/types';
import {
  resolveAvailableLoopbackPort,
  updateRuntimeServicePid,
} from '../main/startupRecovery';
import { containOwnedProcess } from '../ownedProcessJob';
import { ensureLoopbackNoProxy } from '../proxy';
import {
  dataRoot,
  pythonPath,
  workspaceRoot,
  runtimeRoot,
  resolveSharedCudaDir,
  sharedCudaDir,
  solverStateRoot,
  preprocessingOnly,
  setupPreview,
  unifiedSolverLauncher,
} from './bootstrap';

type ServiceState = {
  generation: number;
  launch: string;
  phase: 'starting' | 'ready' | 'failed' | 'stopping';
  child?: ChildProcess;
  startup: Promise<void>;
  cleanup: Promise<void>;
  cancelStartup: (error: Error) => void;
};

type InFlightStart = {
  generation: number;
  configKey: string;
  promise: Promise<void>;
};

type PortResolutionState = {
  generation: number;
  port?: number;
  release?: () => void;
  promise: Promise<number>;
};

const services = new Map<JobBackend, ServiceState>();
const children = new Set<ChildProcess>();
const ownership = new WeakMap<ChildProcess, ReturnType<typeof containOwnedProcess>>();
const childStops = new WeakMap<ChildProcess, Promise<void>>();
let generation = 0;
let stopping: Promise<void> | undefined;
let startSolverInFlight: InFlightStart | null = null;
let mpmPortResolution: PortResolutionState | null = null;
let computePortResolution: PortResolutionState | null = null;

function alive(child?: ChildProcess): child is ChildProcess {
  return Boolean(child?.pid && child.exitCode === null && child.signalCode === null);
}

function isServiceActive(state: ServiceState | undefined, expected: number): boolean {
  return Boolean(
    state &&
      state.generation === expected &&
      (state.phase === 'starting' || (state.phase === 'ready' && alive(state.child)))
  );
}

function hasManagedMpm(): boolean {
  return !preprocessingOnly && !process.env.TIANIX_SOLVER_URL && Boolean(unifiedSolverLauncher);
}

function currentStartConfigKey(): string {
  const managedMpm = hasManagedMpm();
  return JSON.stringify({
    managedMpm,
    setupPreview,
    solverUrl: process.env.TIANIX_SOLVER_URL ?? null,
    storageDir: managedMpm
      ? process.env.TIANIX_MPM_STORAGE_DIR || path.join(solverStateRoot, 'service')
      : null,
    unifiedSolverLauncher: managedMpm ? (unifiedSolverLauncher ?? null) : null,
  });
}

/** A read-only ownership snapshot; never probes ports or starts a service. */
export function ownedSolverBackends(): readonly JobBackend[] {
  return (['mpm', 'compute'] as const).filter((backend) => {
    const state = services.get(backend);
    // Upstream prints readiness after binding. A losing port-collision child
    // must not make the other app's server appear owned by this window.
    return state?.generation === generation && state.phase === 'ready' && alive(state.child);
  });
}

export const SOLVER_STARTUP_TIMEOUT_MS = 60000;

function checkGeneration(expected: number): void {
  if (stopping || expected !== generation) {
    throw new Error('本地计算服务正在停止，本次启动已取消。');
  }
}

export async function restartMpmService(): Promise<void> {
  if (stopping || preprocessingOnly || process.env.TIANIX_SOLVER_URL) return;
  const current = services.get('mpm');
  if (current) {
    current.phase = 'stopping';
    current.cancelStartup(new Error('CUDA 环境已更新，正在重启本地计算服务。'));
    const stopPromise = current.child ? stop(current.child) : current.cleanup;
    current.cleanup = stopPromise;
    try {
      await stopPromise;
    } catch {
      // startSolverService will surface retained child diagnostics if stop failed
    }
    if (services.get('mpm') === current && (!current.child || !children.has(current.child))) {
      services.delete('mpm');
    }
  }
  await startSolverService();
}

export async function startSolverService(): Promise<void> {
  const expected = generation;
  checkGeneration(expected);
  const configKey = currentStartConfigKey();
  if (startSolverInFlight && startSolverInFlight.generation === expected) {
    if (startSolverInFlight.configKey === configKey) {
      return startSolverInFlight.promise;
    }
    throw new Error(
      '本地计算服务的启动配置已变更，当前受管服务仍按原配置运行；请正常停止服务后重启。'
    );
  }
  const entry: InFlightStart = {
    generation: expected,
    configKey,
    promise: Promise.resolve(),
  };
  const run = startSolverServiceOnce(expected).finally(() => {
    if (startSolverInFlight === entry) {
      startSolverInFlight = null;
    }
  });
  entry.promise = run;
  startSolverInFlight = entry;
  return run;
}

// Keep the bound socket through slow startup. The child must bind for itself,
// so release immediately before spawn and retry a collision during that handoff.
async function reservePort(entry: PortResolutionState, preferred: number): Promise<number> {
  entry.release?.();
  const port = await resolveAvailableLoopbackPort(preferred, (release) => {
    entry.release = release;
  });
  if (entry.generation !== generation || stopping) entry.release?.();
  checkGeneration(entry.generation);
  return port;
}

async function ensureMpmPortResolved(expected: number, forceProbe = false, dynamic = false): Promise<string> {
  const existingMpm = services.get('mpm');
  const preferredPort = Number.parseInt(new URL(process.env.TIANIX_MPM_UPSTREAM!).port, 10);
  if (isServiceActive(existingMpm, expected)) {
    return String(preferredPort);
  }
  if (mpmPortResolution && mpmPortResolution.generation === expected) {
    const resolved = await mpmPortResolution.promise;
    checkGeneration(expected);
    return String(resolved);
  }
  if (!forceProbe && process.env.VITEST) {
    return String(preferredPort);
  }
  const entry: PortResolutionState = {
    generation: expected,
    promise: Promise.resolve(preferredPort),
  };
  const run = (async () => {
    const resolved = hasManagedMpm()
      ? await reservePort(entry, dynamic ? 0 : preferredPort)
      : await resolveAvailableLoopbackPort(preferredPort);
    checkGeneration(expected);
    entry.port = resolved;
    if (resolved !== preferredPort) {
      process.env.TIANIX_MPM_UPSTREAM = `http://127.0.0.1:${resolved}`;
    }
    return resolved;
  })().catch((error) => {
    entry.release?.();
    if (mpmPortResolution === entry) mpmPortResolution = null;
    throw error;
  });
  entry.promise = run;
  mpmPortResolution = entry;
  return String(await run);
}

async function ensureComputePortResolved(expected: number, forceProbe = false, dynamic = false): Promise<string> {
  if (setupPreview) return '0';
  const existingCompute = services.get('compute');
  const preferredPort = Number.parseInt(new URL(process.env.SOLVER_API_URL!).port, 10);
  if (isServiceActive(existingCompute, expected)) {
    return String(preferredPort);
  }
  if (computePortResolution && computePortResolution.generation === expected) {
    const resolved = await computePortResolution.promise;
    checkGeneration(expected);
    return String(resolved);
  }
  if (!forceProbe && process.env.VITEST) {
    return String(preferredPort);
  }
  const entry: PortResolutionState = {
    generation: expected,
    promise: Promise.resolve(preferredPort),
  };
  const run = (async () => {
    const reservedMpmPort =
      mpmPortResolution && mpmPortResolution.generation === expected
        ? mpmPortResolution.port
        : undefined;
    let resolved = await reservePort(entry, dynamic ? 0 : preferredPort);
    checkGeneration(expected);
    for (
      let attempt = 0;
      attempt < 5 && reservedMpmPort !== undefined && resolved === reservedMpmPort;
      attempt += 1
    ) {
      resolved = await reservePort(entry, 0);
      checkGeneration(expected);
    }
    if (resolved === reservedMpmPort) throw new Error('无法分配独立计算端口。');
    entry.port = resolved;
    if (resolved !== preferredPort) {
      process.env.SOLVER_API_URL = `http://127.0.0.1:${resolved}`;
    }
    return resolved;
  })().catch((error) => {
    entry.release?.();
    if (computePortResolution === entry) computePortResolution = null;
    throw error;
  });
  entry.promise = run;
  computePortResolution = entry;
  return String(await run);
}

/**
 * Confirm conflict-free local loopback ports for this instance's MPM upstream
 * and compute gateway before spawning the first window's Agent or renderer.
 * Prevents multi-instance races where the first window inherits a default port
 * (e.g. 18788) owned by another PartiCraft instance while sending this
 * instance's random SOLVER_API_KEY (causing HTTP 401).
 */
export async function ensureSolverPortsReady(options?: {
  forceProbe?: boolean;
}): Promise<{ solverApiUrl: string; mpmUpstreamUrl: string }> {
  const expected = generation;
  checkGeneration(expected);
  const forceProbe = options?.forceProbe === true;

  if (!preprocessingOnly && !process.env.TIANIX_SOLVER_URL && process.env.TIANIX_MPM_UPSTREAM) {
    await ensureMpmPortResolved(expected, forceProbe);
    checkGeneration(expected);
  }

  if (setupPreview) {
    if (process.env.SOLVER_API_URL?.endsWith(':0') && startSolverInFlight?.generation === expected) {
      try {
        await startSolverInFlight.promise;
      } catch {
        // Leave startup error handling to the solver lifecycle caller.
      }
    }
  } else if (process.env.SOLVER_API_URL) {
    await ensureComputePortResolved(expected, forceProbe);
    // During the bind handoff a retry can still change the gateway URL.
    // A reserved port while MPM is booting is already safe to publish.
    if (services.get('compute')?.phase === 'starting' && startSolverInFlight?.generation === expected) {
      await startSolverInFlight.promise;
    }
    checkGeneration(expected);
  }

  return {
    solverApiUrl: process.env.SOLVER_API_URL ?? '',
    mpmUpstreamUrl: process.env.TIANIX_MPM_UPSTREAM ?? '',
  };
}

async function startSolverServiceOnce(expected: number): Promise<void> {
  checkGeneration(expected);
  if (hasManagedMpm()) {
    const storageDir = process.env.TIANIX_MPM_STORAGE_DIR || path.join(solverStateRoot, 'service');
    let upstreamPort = new URL(process.env.TIANIX_MPM_UPSTREAM!).port;
    if (!isServiceActive(services.get('mpm'), expected)) {
      if (mpmPortResolution && mpmPortResolution.generation === expected) {
        if (mpmPortResolution.port !== undefined) {
          upstreamPort = String(mpmPortResolution.port);
        } else {
          upstreamPort = String(await mpmPortResolution.promise);
          checkGeneration(expected);
        }
      } else if (!process.env.VITEST) {
        upstreamPort = await ensureMpmPortResolved(expected);
        checkGeneration(expected);
      }
    }
    await start(
      'mpm',
      'mpm-unified-engine',
      unifiedSolverLauncher!,
      ['serve', '--root', storageDir, '--port', upstreamPort, '--token-env', 'TIANIX_MPM_UPSTREAM_KEY'],
      expected
    );
  } else if (
    !preprocessingOnly &&
    !process.env.TIANIX_SOLVER_URL &&
    process.env.TIANIX_MPM_UPSTREAM &&
    !process.env.VITEST
  ) {
    // Keep TIANIX_MPM_UPSTREAM pointed at a conflict-free unoccupied loopback port
    // so tianix_compute.server cleanly returns 503 SOLVER_NOT_INSTALLED instead of
    // hitting a foreign process or another PartiCraft instance on default 18789.
    await ensureMpmPortResolved(expected);
    checkGeneration(expected);
  }
  checkGeneration(expected);
  let computePort = setupPreview ? '0' : new URL(process.env.SOLVER_API_URL!).port;
  if (!setupPreview && !isServiceActive(services.get('compute'), expected)) {
    if (computePortResolution && computePortResolution.generation === expected) {
      if (computePortResolution.port !== undefined) {
        computePort = String(computePortResolution.port);
      } else {
        computePort = String(await computePortResolution.promise);
        checkGeneration(expected);
      }
    } else if (!process.env.VITEST) {
      computePort = await ensureComputePortResolved(expected);
      checkGeneration(expected);
    }
  }
  await start(
    'compute',
    'tianix-compute',
    'tianix_compute.server',
    [
      '--port',
      computePort,
      '--state-dir',
      path.join(dataRoot, 'compute'),
      '--upstream',
      process.env.TIANIX_MPM_UPSTREAM!,
      ...['apps', 'services', 'products', 'packages', 'adapters', 'dist'].flatMap((p) => [
        '--protected-root',
        path.join(workspaceRoot, p),
      ]),
      '--protected-root',
      runtimeRoot,
    ],
    expected
  );
  checkGeneration(expected);
}

async function start(
  backend: JobBackend,
  service: string,
  module: string,
  args: string[],
  expected: number,
  retries = 3
): Promise<void> {
  checkGeneration(expected);
  const launch = JSON.stringify([module, args]);
  const current = services.get(backend);
  if (current) {
    if (
      current.generation === expected &&
      (current.phase === 'starting' || (current.phase === 'ready' && alive(current.child)))
    ) {
      if (current.launch !== launch) {
        throw new Error(
          '本地计算服务的启动配置已变更，当前受管服务仍按原配置运行；请正常停止服务后重启。'
        );
      }
      return current.startup;
    }
    // Reap our failed child before retrying the same endpoint. Concurrent
    // retries then converge on the new starting state instead of double spawn.
    await current.cleanup;
    checkGeneration(expected);
    if (alive(current.child) || (current.child && children.has(current.child))) {
      throw new Error('上一次本地计算服务尚未停止，未重复启动；请查看诊断日志。');
    }
    if (services.get(backend) === current) services.delete(backend);
    return start(backend, service, module, args, expected, retries);
  }

  let accept!: () => void;
  let reject!: (error: Error) => void;
  let settled = false;
  const state: ServiceState = {
    generation: expected,
    launch,
    phase: 'starting',
    startup: new Promise<void>((resolve, fail) => {
      accept = resolve;
      reject = fail;
    }),
    cleanup: Promise.resolve(),
    cancelStartup: (error) => finish(error),
  };
  services.set(backend, state);
  const timer = setTimeout(
    () => failed(new Error('本地计算服务启动超时，请查看诊断日志。')),
    SOLVER_STARTUP_TIMEOUT_MS
  );
  function finish(error?: Error) {
    if (settled) return;
    settled = true;
    clearTimeout(timer);
    if (error) reject(error);
    else accept();
  }
  function failed(error: Error) {
    if (state.phase === 'failed' || state.phase === 'stopping') return;
    const failedDuringStartup = state.phase === 'starting';
    state.phase = 'failed';
    if (failedDuringStartup) {
      if (backend === 'mpm' && mpmPortResolution?.generation === expected) {
        mpmPortResolution.release?.();
        mpmPortResolution = null;
      } else if (backend === 'compute' && computePortResolution?.generation === expected) {
        computePortResolution.release?.();
        computePortResolution = null;
      }
    }
    state.cleanup = state.child ? stop(state.child) : Promise.resolve();
    // Startup callers await startup, not this independent cleanup promise.
    // Keep its original rejection for retry/quit while observing it now.
    void state.cleanup.catch(() => {});
    finish(error);
  }

  const logPath = path.join(dataRoot, 'logs', `${service}.log`);
  const bindConflict = /EADDRINUSE|address already in use|(?:WinError|Errno) 10048|only one usage of each socket address/i;
  let bindFailed = false;
  const stderrTailChunks: string[] = [];
  let stream: fs.WriteStream | undefined;
  let logBroken = false;
  function logFailed(error: Error) {
    if (logBroken) return;
    logBroken = true;
    if (stream) state.child?.stderr?.unpipe(stream);
    state.child?.stderr?.resume();
    if (state.phase === 'starting') failed(error);
    else console.error('计算服务诊断日志暂不可写，计算仍继续。', error);
  }
  try {
    stream = fs.createWriteStream(logPath, { flags: 'a' });
    stream.on('error', logFailed);
    const resolvedSharedCudaDir =
      process.env.PARTICRAFT_SHARED_CUDA_DIR?.trim() ||
      (typeof resolveSharedCudaDir === 'function' ? resolveSharedCudaDir(process.env) : sharedCudaDir);
    const environment: NodeJS.ProcessEnv = {
      ...process.env,
      ...(resolvedSharedCudaDir ? { PARTICRAFT_SHARED_CUDA_DIR: resolvedSharedCudaDir } : {}),
      OPENBLAS_NUM_THREADS: '1',
      OMP_NUM_THREADS: '1',
      MKL_NUM_THREADS: '1',
      NUMEXPR_NUM_THREADS: '1',
    };
    ensureLoopbackNoProxy(environment);
    const allowUpstreamToken =
      backend === 'compute' || (backend === 'mpm' && Boolean(unifiedSolverLauncher));
    for (const key of Object.keys(environment)) {
      if (
        /(?:KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL)/i.test(key) &&
        !(
          (backend === 'compute' && ['SOLVER_API_KEY', 'TIANIX_MPM_UPSTREAM_KEY'].includes(key)) ||
          (allowUpstreamToken && key === 'TIANIX_MPM_UPSTREAM_KEY')
        )
      ) {
        delete environment[key];
      }
    }
    const notBefore = Date.now() / 1000;
    const isNativeBinary = module.toLowerCase().endsWith('.exe');
    const spawnExecutable = isNativeBinary
      ? module
      : backend === 'mpm' && unifiedSolverLauncher && process.env.PARTICRAFT_UNIFIED_PYTHON
        ? process.env.PARTICRAFT_UNIFIED_PYTHON
        : pythonPath;
    const spawnArgs = isNativeBinary
      ? args
      : ['-I', '-u', '-X', 'utf8', ...(module.endsWith('.py') ? [module] : ['-m', module]), ...args];
    const reservation = backend === 'mpm' ? mpmPortResolution : computePortResolution;
    reservation?.release?.();
    if (reservation) reservation.release = undefined;
    const child = spawn(spawnExecutable, spawnArgs, {
      windowsHide: true,
      stdio: ['ignore', 'pipe', 'pipe'],
      env: environment,
    });
    state.child = child;
    children.add(child);
    if (!process.env.VITEST && child.pid) {
      updateRuntimeServicePid(
        dataRoot,
        backend,
        {
          pid: child.pid,
          executable: spawnExecutable,
          expectedToken: module,
          startedAtMs: Math.round(notBefore * 1000),
        },
        runtimeRoot
      );
    }
    let contained = process.platform !== 'win32';
    let bannerReady = false;
    const dynamicCompute = backend === 'compute' && setupPreview;
    let boundPort: number | undefined;
    const ready = () => {
      if (
        bannerReady &&
        contained &&
        state.phase === 'starting' &&
        alive(child) &&
        expected === generation &&
        !stopping
      ) {
        if (boundPort !== undefined) process.env.SOLVER_API_URL = `http://127.0.0.1:${boundPort}`;
        state.phase = 'ready';
        finish();
      }
    };
    let pending = '';
    child.stdout?.on('data', (data: Buffer) => {
      if (!logBroken && !stream?.destroyed) stream?.write(data);
      pending += data.toString();
      if (state.phase === 'starting' && bindConflict.test(pending)) bindFailed = true;
      const lines = pending.split('\n');
      pending = lines.pop()!;
      for (const line of lines) {
        try {
          const message = JSON.parse(line);
          if (dynamicCompute && message.service === service) {
            if (!Number.isInteger(message.port) || message.port < 1 || message.port > 65535) {
              continue;
            }
            boundPort = message.port;
          }
          if (
            backend === 'mpm'
              ? ((message.protocol === 'tianix-solver-integration' && message.version === '1.0.0') ||
                  message.event === 'ready') &&
                message.url === process.env.TIANIX_MPM_UPSTREAM
              : message.service === service
          ) {
            bannerReady = true;
            ready();
          }
        } catch {
          /* diagnostic line */
        }
      }
    });
    child.stderr?.on('data', (data: Buffer | string) => {
      const text = typeof data === 'string' ? data : data.toString('utf8');
      if (text) {
        if (state.phase === 'starting' && bindConflict.test(text)) bindFailed = true;
        stderrTailChunks.push(text.slice(-2000));
        if (stderrTailChunks.length > 10) stderrTailChunks.shift();
      }
    });
    child.stderr?.pipe(stream, { end: false });
    child.on('error', (error) => {
      // A ready child's operational error (for example a failed signal) is
      // not evidence that its running solver/jobs exited. Observe real exit.
      if (state.phase === 'ready' && alive(child)) {
        console.error('计算服务进程操作失败，正在等待真实进程状态。', error);
        return;
      }
      if (bindConflict.test(error.message)) bindFailed = true;
      failed(error);
      if (!child.pid) {
        children.delete(child);
        stream?.end();
      }
    });
    child.once('exit', (code, signal) => {
      // A root exit does not prove its workers exited. Retain the job until
      // its accounting confirms zero active processes, including after a crash.
      if (!ownership.has(child)) children.delete(child);
      if (!process.env.VITEST) updateRuntimeServicePid(dataRoot, backend, undefined, runtimeRoot);
      stream?.end();
      const exitStatus = formatSolverExitStatus(code, signal);
      const logTail = readSolverLogTail(logPath, stderrTailChunks, [
        process.env.SOLVER_API_KEY,
        process.env.TIANIX_MPM_UPSTREAM_KEY,
        process.env.MPM_STUDIO_BRIDGE_TOKEN,
      ]);
      const tailSuffix = logTail ? `\n诊断日志末尾（${logPath}）：\n${logTail}` : '';
      failed(new Error(`本地计算服务退出（${exitStatus}），请查看诊断日志。${tailSuffix}`));
    });
    if (process.platform === 'win32' && child.pid) {
      const owned = containOwnedProcess(child, {
        executable: spawnExecutable,
        pythonPath,
        runtimeRoot,
        notBefore,
      });
      ownership.set(child, owned);
      void owned.ready.then(() => {
        contained = true;
        ready();
      }, failed);
    }
  } catch (error) {
    stream?.end();
    failed(error instanceof Error ? error : new Error(String(error)));
  }
  try {
    await state.startup;
  } catch (error) {
    // Only consider this child's diagnostics. A shared log may contain a
    // previous instance's bind failure or an unrelated nonzero exit.
    const collision = bindFailed || (error as NodeJS.ErrnoException).code === 'EADDRINUSE' ||
      bindConflict.test(stderrTailChunks.join(''));
    if (!collision || !retries || state.phase !== 'failed') throw error;
    await state.cleanup;
    checkGeneration(expected);
    const port = backend === 'mpm'
      ? await ensureMpmPortResolved(expected, true, true)
      : await ensureComputePortResolved(expected, true, true);
    checkGeneration(expected);
    const next = [...args];
    next[next.indexOf('--port') + 1] = port;
    // The new child inherits the updated URLs with this same instance's keys.
    return start(backend, service, module, next, expected, retries - 1);
  }
}

const MAX_LOG_TAIL_CHARS = 600;
const MAX_LOG_TAIL_LINES = 8;

export function formatSolverExitStatus(
  code: number | null,
  signal: NodeJS.Signals | null
): string {
  if (code !== null && code !== undefined) {
    if (code === 0) return '0';
    const hex = `0x${(code >>> 0).toString(16).toUpperCase().padStart(8, '0')}`;
    return `${code} / ${hex}`;
  }
  if (signal) return signal;
  return 'unknown';
}

function redactSolverDiagnostics(
  raw: string,
  secrets: readonly (string | undefined)[]
): string {
  let sanitized = raw.trim();
  if (!sanitized) return '';
  for (const secret of secrets) {
    if (secret && secret.length >= 4) {
      sanitized = sanitized.split(secret).join('[REDACTED]');
    }
  }
  sanitized = sanitized
    .replace(/(Bearer\s+)[A-Za-z0-9._~+/=-]+/gi, '$1[REDACTED]')
    .replace(/((?:api[_-]?key|token|secret|password)\s*[=:]\s*)([^\s'"`,;]+)/gi, '$1[REDACTED]')
    .replace(/\bsk-[A-Za-z0-9_-]{8,}\b/g, '[REDACTED]')
    .replace(/(https?:\/\/[^/\s:@]+:)([^/\s@]+)(@)/gi, '$1[REDACTED]$3');
  const lines = sanitized
    .split(/\r?\n/)
    .map((line) => line.trimEnd())
    .filter((line) => line.trim().length > 0);
  if (!lines.length) return '';
  let tail = lines.slice(-MAX_LOG_TAIL_LINES).join('\n');
  if (tail.length > MAX_LOG_TAIL_CHARS) {
    tail = `...${tail.slice(-(MAX_LOG_TAIL_CHARS - 3))}`;
  }
  return tail;
}

function readSolverLogTail(
  logPath: string,
  fallbackChunks: readonly string[],
  secrets: readonly (string | undefined)[]
): string {
  let raw = '';
  if (typeof fs.readFileSync === 'function') {
    try {
      const content = fs.readFileSync(logPath, 'utf8');
      if (typeof content === 'string' && content.trim()) {
        raw = content.length > 8192 ? content.slice(-8192) : content;
      }
    } catch {
      // Fall back to in-memory stderr capture when the log file is unavailable.
    }
  }
  if (!raw && fallbackChunks.length > 0) {
    raw = fallbackChunks.join('');
  }
  return redactSolverDiagnostics(raw, secrets);
}

export function stopSolverService(): Promise<void> {
  if (stopping) return stopping;
  // Invalidate await continuations synchronously. An old MPM startup must
  // never spawn compute after stopping has already begun.
  generation += 1;
  startSolverInFlight = null;
  mpmPortResolution?.release?.();
  computePortResolution?.release?.();
  mpmPortResolution = null;
  computePortResolution = null;
  for (const state of services.values()) {
    state.phase = 'stopping';
    state.cancelStartup(new Error('本地计算服务正在停止，本次启动已取消。'));
  }
  stopping = Promise.allSettled([...children].map(stop))
    .then((results) => {
      for (const [backend, state] of services) {
        if (state.child && children.has(state.child)) {
          // A denied termination is not proof of exit. Retain the exact
          // child handle so a later explicit retry cannot double-spawn it.
          state.phase = 'failed';
          state.cleanup = Promise.resolve();
        } else services.delete(backend);
      }
      const failures = results.filter(
        (result): result is PromiseRejectedResult => result.status === 'rejected'
      );
      if (failures.length)
        throw new AggregateError(
          failures.map((result) => result.reason),
          '本软件启动的计算服务退出未全部确认。\n' +
            failures.map((result) => String(result.reason)).join('\n')
        );
    })
    .finally(() => {
      stopping = undefined;
    });
  return stopping;
}

function stop(owned: ChildProcess): Promise<void> {
  const pending = childStops.get(owned);
  if (pending) return pending;
  const stopped = (async () => {
    const job = ownership.get(owned);
    if (job) {
      // Reuse the verified Windows job guard: no WMI/taskkill permission is
      // needed, descendants inherit ownership, and recycled PIDs are refused.
      let contained = false;
      try {
        await job.ready;
        contained = true;
      } catch {
        // Never expose a service whose containment failed. Only its retained
        // startup handle is eligible for this fallback, never a PID lookup.
      }
      if (contained) await job.stop();
      await waitForExit(owned, !contained);
    } else await waitForExit(owned, true);
    children.delete(owned);
  })().catch((error) => {
    childStops.delete(owned);
    throw new Error(`计算服务 PID ${owned.pid}：${String(error)}`, { cause: error });
  });
  childStops.set(owned, stopped);
  return stopped;
}

function waitForExit(owned: ChildProcess, terminate: boolean): Promise<void> {
  if (!alive(owned)) return Promise.resolve();
  return new Promise<void>((resolve, reject) => {
    let settled = false;
    const finish = (error?: Error) => {
      if (settled) return;
      settled = true;
      clearTimeout(deadline);
      owned.off('exit', exited);
      if (error) reject(error);
      else resolve();
    };
    const exited = () => finish();
    const deadline = setTimeout(
      () => finish(new Error('本软件启动的计算服务退出未确认，请重试。')),
      5000
    );
    owned.once('exit', exited);
    if (terminate) {
      try {
        owned.kill('SIGKILL');
        if (!alive(owned)) finish();
      } catch (error) {
        finish(error instanceof Error ? error : new Error(String(error)));
      }
    }
  });
}
