import { execFile } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { existsSync, readFileSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { promisify } from 'node:util';
import { app } from 'electron';
import type { CudaSetupTask, CudaStatus, CudaVersions, EnvironmentReport } from '../compute/types';
import { fetchLoopback } from '../proxy';
import {
  dataRoot,
  independentCad,
  preprocessingOnly,
  projectsRoot,
  pythonPath,
  resolveSharedCudaDir,
  runtimeRoot,
  unifiedSolverLauncher,
} from '../tianix/bootstrap';
import {
  collectSystemGpuAdapters,
  getActiveStartupBackend,
  getGpuRenderState,
} from './gpuConfig';
import { restartMpmService } from '../tianix/solverProcess';

const exec = promisify(execFile);
let checking: Promise<EnvironmentReport> | undefined;
let currentSetup:
  | {
      snapshot: CudaSetupTask;
      child: import('node:child_process').ChildProcess;
      pause: () => void;
      finished: Promise<void>;
    }
  | undefined;
let lastSetup: CudaSetupTask | undefined;
const runtimeVariables = new Set([
  'SYSTEMROOT',
  'WINDIR',
  'SYSTEMDRIVE',
  'PATH',
  'TEMP',
  'TMP',
  'USERPROFILE',
  'LOCALAPPDATA',
  'APPDATA',
  'PUBLIC',
  'COMSPEC',
  'PATHEXT',
  'PROGRAMDATA',
  'CUDA_PATH',
  'CUDA_VISIBLE_DEVICES',
  'HTTP_PROXY',
  'HTTPS_PROXY',
  'ALL_PROXY',
  'NO_PROXY',
  'SSL_CERT_FILE',
  'SSL_CERT_DIR',
  'REQUESTS_CA_BUNDLE',
  'CURL_CA_BUNDLE',
  'PYTHONUTF8',
  'PYTHONIOENCODING',
  'PARTICRAFT_SHARED_CUDA_DIR',
  'PARTICRAFT_CUDA_ROOT',
  'PARTICRAFT_CUDA_WHEEL_DIR',
  'PARTICRAFT_PYPI_MIRROR',
  'PARTICRAFT_GEOMETRY_RENDERER',
]);

function isRemoteSolverUrl(rawUrl: string | undefined): boolean {
  if (!rawUrl?.trim()) return false;
  try {
    const host = new URL(rawUrl.trim()).hostname.toLowerCase();
    return host !== '127.0.0.1' && host !== 'localhost' && host !== '::1';
  } catch {
    return false;
  }
}

export function getSharedCudaDir(): string {
  return resolveSharedCudaDir(process.env);
}

function probeEnvironment() {
  return {
    ...Object.fromEntries(
      Object.entries(process.env).filter(([name]) => runtimeVariables.has(name.toUpperCase()))
    ),
    PARTICRAFT_SHARED_CUDA_DIR: getSharedCudaDir(),
  };
}

function nativeProbeEnvironment() {
  const env: NodeJS.ProcessEnv = probeEnvironment();
  // Only the native launcher validates and uses this private cache root.
  const key = 'PARTICRAFT_RUNTIME_CACHE_DIR';
  const value =
    process.env[key] ??
    Object.entries(process.env).find(([name]) => name.toUpperCase() === key)?.[1];
  if (value !== undefined) env[key] = value;
  return env;
}

function cudaWorker(action: 'inspect' | 'configure', id?: string) {
  const cudaDir = getSharedCudaDir();
  return exec(
    pythonPath,
    [
      '-I',
      '-B',
      '-X',
      'utf8',
      '-m',
      'tianix_solver_mcp.cuda_setup',
      action,
      cudaDir,
      ...(id ? [id] : []),
    ],
    {
      windowsHide: true,
      timeout: action === 'configure' ? 15 * 60_000 : 30_000,
      maxBuffer: 65536,
      encoding: 'utf8',
      env: probeEnvironment(),
    }
  );
}

function savedCudaSetup(): CudaSetupTask | undefined {
  try {
    return JSON.parse(
      readFileSync(path.join(getSharedCudaDir(), 'task.json'), 'utf8')
    ) as CudaSetupTask;
  } catch {
    return undefined;
  }
}

export function getCudaSetup(): CudaSetupTask | null {
  const saved = savedCudaSetup();
  if (currentSetup) {
    const current = currentSetup.snapshot;
    if (saved?.id !== current.id) return current;
    // The worker still owns its file lock until it exits. Keep the controls
    // disabled through that handoff so Resume or Reconfigure can start a run.
    return { ...saved, state: current.state };
  }
  if (lastSetup) return lastSetup;
  if (saved?.state === 'running') return { ...saved, state: 'paused' };
  return saved ?? null;
}

async function refreshComputeGatewayRuntime(): Promise<void> {
  const apiUrl = process.env.SOLVER_API_URL?.trim();
  const apiKey = process.env.SOLVER_API_KEY?.trim();
  if (!apiUrl || !apiKey) return;
  try {
    const parsed = new URL(apiUrl);
    const host = parsed.hostname.toLowerCase();
    if (
      (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') ||
      (host !== '127.0.0.1' && host !== 'localhost' && host !== '::1' && host !== '[::1]')
    ) {
      return;
    }
    const response = await fetchLoopback(
      `${apiUrl.replace(/\/+$/, '')}/compute/v1/runtime/refresh`,
      {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${apiKey}`,
          'X-API-Key': apiKey,
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({ restart_upstream: false }),
        redirect: 'error',
        signal: AbortSignal.timeout(3000),
      }
    );
    if (response && !response.ok) {
      console.warn('CUDA setup completed, compute gateway refresh returned HTTP', response.status);
    }
  } catch (error) {
    console.warn('CUDA setup completed, compute gateway refresh deferred:', error);
  }
}

export function startCudaSetup(): CudaSetupTask {
  if (currentSetup) return getCudaSetup()!;
  const previous = getCudaSetup();
  const snapshot: CudaSetupTask = {
    id: randomUUID(),
    state: 'running',
    phase: 'checking',
    downloaded: previous?.downloaded ?? 0,
    total: previous?.total ?? 0,
    percent: previous?.percent ?? 0,
    activeMirror: previous?.activeMirror ?? null,
    mirrorUrl: previous?.mirrorUrl ?? null,
  };
  const worker = cudaWorker('configure', snapshot.id);
  const childInput = worker.child.stdin;
  // A worker may finish while the pause request is in transit.
  childInput?.on('error', () => {});
  const finished = worker
    .then(
      () => {},
      (error) => console.error('CUDA setup worker stopped', error)
    )
    .finally(async () => {
      try {
        const saved = savedCudaSetup();
        if (saved?.id !== snapshot.id || saved.state === 'running') {
          lastSetup = {
            ...(saved?.id === snapshot.id ? saved : snapshot),
            state: snapshot.state === 'pausing' ? 'paused' : 'failed',
          };
        } else if (saved.state === 'completed') {
          try {
            await restartMpmService();
          } catch (error) {
            console.warn('CUDA setup completed, solver warm-up deferred:', error);
          }
          await refreshComputeGatewayRuntime();
        }
      } finally {
        currentSetup = undefined;
      }
    });
  lastSetup = undefined;
  currentSetup = {
    snapshot,
    child: worker.child,
    finished,
    pause: () => childInput?.end('pause'),
  };
  return snapshot;
}

export function pauseCudaSetup(): CudaSetupTask | null {
  if (currentSetup && currentSetup.snapshot.state !== 'pausing') {
    currentSetup.snapshot.state = 'pausing';
    currentSetup.pause();
  }
  return getCudaSetup();
}

export async function stopCudaSetup(): Promise<void> {
  const setup = currentSetup;
  if (!setup) return;
  pauseCudaSetup();
  const timeout = (ms: number) =>
    new Promise<'timeout'>((resolve) => setTimeout(() => resolve('timeout'), ms));
  const outcome = await Promise.race([setup.finished.then(() => 'exited' as const), timeout(1500)]);
  if (outcome === 'timeout' && currentSetup === setup) {
    try {
      setup.child.kill();
    } catch {
      // ignore if already exited
    }
    await Promise.race([setup.finished, timeout(500)]);
  }
}

async function checkSolver(): Promise<EnvironmentReport['solver']> {
  if (unifiedSolverLauncher && existsSync(unifiedSolverLauncher)) {
    const isExe = unifiedSolverLauncher.toLowerCase().endsWith('.exe');
    const runner = isExe
      ? unifiedSolverLauncher
      : process.env.PARTICRAFT_UNIFIED_PYTHON || pythonPath;
    const args = isExe
      ? ['--check-cuda']
      : ['-I', '-B', '-X', 'utf8', unifiedSolverLauncher, '--check-cuda'];
    try {
      const { stdout } = await exec(runner, args, {
        windowsHide: true,
        timeout: 25000,
        maxBuffer: 65536,
        encoding: 'utf8',
        env: isExe ? nativeProbeEnvironment() : probeEnvironment(),
      });
      const parsed = JSON.parse(stdout.trim());
      if (
        parsed?.status === 'ready' ||
        parsed?.status === 'no-device' ||
        parsed?.status === 'dependency-missing'
      ) {
        return parsed.status;
      }
    } catch {
      return 'managed-unchecked';
    }
    return 'managed-unchecked';
  }
  if (process.env.TIANIX_SOLVER_URL && process.env.TIANIX_SOLVER_KEY) {
    try {
      const response = await fetchLoopback(
        `${process.env.TIANIX_SOLVER_URL.replace(/\/+$/, '')}/solver/v1/solvers`,
        {
          headers: { Authorization: `Bearer ${process.env.TIANIX_SOLVER_KEY}` },
          redirect: 'error',
          signal: AbortSignal.timeout(5000),
        }
      );
      if (response.ok) {
        const value = await response.json();
        if (
          Array.isArray(value?.solvers) &&
          value.solvers.some((item: { solver?: { id?: string } }) => item?.solver?.id)
        )
          return 'remote-ready';
      }
    } catch {
      return 'remote-unavailable';
    }
    return 'remote-unavailable';
  }
  return 'not-configured';
}

export function checkEnvironment(): Promise<EnvironmentReport> {
  if (checking) return checking;
  const check = exec(
    pythonPath,
    ['-I', '-B', '-X', 'utf8', '-m', 'tianix_solver_mcp.environment_check'],
    {
      windowsHide: true,
      timeout: 22000,
      encoding: 'utf8',
      maxBuffer: 131072,
      env: {
        ...probeEnvironment(),
        PARTICRAFT_RUNTIME_ROOT: runtimeRoot,
        TIANIX_DATA_DIR: dataRoot,
        TIANIX_PROJECTS_DIR: projectsRoot,
      },
    }
  ).then(
    ({ stdout }) =>
      JSON.parse(stdout) as {
        graphics: EnvironmentReport['graphics'];
        results: EnvironmentReport['results'];
        free_disk_bytes: number;
        cpu_cores?: number;
        total_ram_bytes?: number;
        available_ram_bytes?: number;
        managed_solver: boolean;
        precision_cad_ready?: boolean;
        gpu_adapters?: Array<{
          name?: string;
          vendorId?: string;
          deviceId?: string;
          vendorName?: string;
          driverVersion?: string;
          isSoftware?: boolean;
          memoryMB?: number;
        }>;
      }
  );
  const cudaCheck = cudaWorker('inspect')
    .then(({ stdout }) => JSON.parse(stdout) as { status: CudaStatus; versions?: CudaVersions })
    .catch(() => ({ status: 'check-failed' as const, versions: undefined }));
  checking = Promise.all([check, checkSolver(), cudaCheck])
    .then(async ([local, solver, cuda]) => {
      const featureStatus = (app.getGPUFeatureStatus?.() ?? {}) as {
        webgl?: string;
        webgl2?: string;
        vulkan?: string;
      };
      const webglFeature = featureStatus.webgl2 ?? featureStatus.webgl;
      const gpuRenderState = getGpuRenderState();
      const gpuAdapters = await collectSystemGpuAdapters(local.gpu_adapters ?? []);
      const effectiveCuda = solver === 'ready' ? 'ready' : cuda.status;
      const systemInfo = {
        cpuCores: local.cpu_cores || os.cpus().length || 1,
        totalRamBytes: local.total_ram_bytes || os.totalmem(),
        availableRamBytes: local.available_ram_bytes || os.freemem(),
        lowDiskWarning:
          Number.isFinite(local.free_disk_bytes) &&
          local.free_disk_bytes >= 0 &&
          local.free_disk_bytes < 2 * 1024 ** 3,
      };
      return {
        graphics:
          independentCad && local.graphics === 'unchecked'
            ? studioGraphicsStatus(featureStatus)
            : local.graphics,
        precisionCadReady: local.precision_cad_ready,
        results: local.results,
        freeDiskBytes: local.free_disk_bytes,
        systemInfo,
        cuda: effectiveCuda,
        cudaVersions: cuda.versions,
        solver:
          solver === 'not-configured' && local.managed_solver && !preprocessingOnly
            ? 'managed-unchecked'
            : solver,
        gpuAdapters,
        graphicsDetails: {
          webgl: String(featureStatus.webgl ?? 'unknown'),
          webgl2: String(webglFeature ?? 'unknown'),
          vulkan: typeof featureStatus.vulkan === 'string' ? featureStatus.vulkan : undefined,
          activeBackend: getActiveStartupBackend(),
          configuredBackend: gpuRenderState.graphicsBackend,
          restartRequired: gpuRenderState.restartRequired,
        },
        gpuRenderState,
        computeSummary: {
          edition: preprocessingOnly ? ('preprocessing' as const) : ('full' as const),
          localCudaSupported:
            effectiveCuda === 'ready' ||
            effectiveCuda === 'missing' ||
            effectiveCuda === 'runtime-error',
          localCudaReady: effectiveCuda === 'ready',
          remoteConfigured: Boolean(
            isRemoteSolverUrl(process.env.TIANIX_SOLVER_URL) && process.env.TIANIX_SOLVER_KEY
          ),
        },
      };
    })
    .finally(() => {
      checking = undefined;
    });
  return checking;
}

function studioGraphicsStatus(
  features: { webgl?: string; webgl2?: string } = (app.getGPUFeatureStatus?.() ?? {}) as {
    webgl?: string;
    webgl2?: string;
  }
): EnvironmentReport['graphics'] {
  const webglStatus = features.webgl2 ?? features.webgl;
  if (webglStatus?.startsWith('enabled')) return 'hardware';
  if (webglStatus?.endsWith('_software')) return 'software';
  return webglStatus ? 'unavailable' : 'unchecked';
}
