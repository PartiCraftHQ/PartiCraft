import { EventEmitter } from 'node:events';
import path from 'node:path';
import { PassThrough, Writable } from 'node:stream';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  spawn: vi.fn(),
  log: vi.fn(),
  contain: vi.fn(),
  resolveAvailableLoopbackPort: vi.fn(async (preferred: number) => preferred),
  updateRuntimeServicePid: vi.fn(),
  preprocessing: false,
  setupPreview: false,
  unifiedSolverLauncher: null as string | null,
}));
vi.mock('node:child_process', () => ({ spawn: mocks.spawn, default: { spawn: mocks.spawn } }));
vi.mock('../ownedProcessJob', () => ({ containOwnedProcess: mocks.contain }));
vi.mock('../main/startupRecovery', () => ({
  resolveAvailableLoopbackPort: mocks.resolveAvailableLoopbackPort,
  updateRuntimeServicePid: mocks.updateRuntimeServicePid,
}));
vi.mock('node:fs', () => ({ default: { createWriteStream: mocks.log } }));
vi.mock('./bootstrap', () => ({
  dataRoot: 'C:/owned-data',
  pythonPath: 'C:/owned-runtime/python.exe',
  workspaceRoot: 'C:/owned-workspace',
  runtimeRoot: 'C:/owned-runtime',
  sharedCudaDir: 'C:/user/appData/Tianix/shared-cuda',
  resolveSharedCudaDir: (env: NodeJS.ProcessEnv = process.env) =>
    env.PARTICRAFT_SHARED_CUDA_DIR?.trim() || 'C:/user/appData/Tianix/shared-cuda',
  solverStateRoot: 'C:/existing-mpm-state',
  solverTokenFile: 'C:/existing-mpm-state/service.token',
  get preprocessingOnly() {
    return mocks.preprocessing;
  },
  get setupPreview() {
    return mocks.setupPreview;
  },
  get unifiedSolverLauncher() {
    return mocks.unifiedSolverLauncher;
  },
}));

class Child extends EventEmitter {
  pid: number | undefined;
  exitCode: number | null = null;
  signalCode: string | null = null;
  killed = false;
  stdout = new PassThrough();
  stderr = new PassThrough();
  constructor(
    pid: number,
    readonly module: string
  ) {
    super();
    this.pid = pid;
  }
  ready(port?: number) {
    this.stdout.write(
      JSON.stringify(
        this.module === 'tianix_compute.server'
          ? { service: 'tianix-compute', port }
          : {
              protocol: 'tianix-solver-integration',
              version: '1.0.0',
              url: process.env.TIANIX_MPM_UPSTREAM,
            }
      ) + '\n'
    );
  }
  exit(code = 0, signal: string | null = null) {
    this.exitCode = code;
    this.signalCode = signal;
    this.emit('exit', code, signal);
  }
  kill = vi.fn(() => {
    this.killed = true;
    this.exit(0, 'SIGTERM');
    return true;
  });
}

describe('owned solver service lifecycle', () => {
  let module: typeof import('./solverProcess');
  let spawned: Child[];
  let killers: Array<{ target: Child; process: EventEmitter }>;
  let holdKill: boolean;

  async function flush() {
    for (let i = 0; i < 8; i++) await Promise.resolve();
  }
  function finishKillers() {
    for (const killer of killers.splice(0)) {
      killer.target.exit(0, 'SIGTERM');
      killer.process.emit('exit', 0);
    }
  }
  async function startBoth() {
    const starting = module.startSolverService();
    await flush();
    spawned.at(-1)!.ready();
    await flush();
    spawned.at(-1)!.ready();
    await starting;
  }

  beforeEach(async () => {
    vi.resetModules();
    vi.clearAllMocks();
    mocks.preprocessing = false;
    mocks.setupPreview = false;
    mocks.unifiedSolverLauncher = 'C:/owned-runtime/unified-solver/mpm-solver.exe';
    spawned = [];
    killers = [];
    holdKill = false;
    vi.stubEnv('TIANIX_MPM_UPSTREAM', 'http://127.0.0.1:18789');
    vi.stubEnv('SOLVER_API_URL', 'http://127.0.0.1:18788');
    vi.stubEnv('TIANIX_SOLVER_URL', undefined);
    vi.stubEnv('TIANIX_MPM_STORAGE_DIR', undefined);
    mocks.log.mockImplementation(
      () =>
        new Writable({
          write(_data, _encoding, done) {
            done();
          },
        })
    );
    mocks.spawn.mockImplementation((command: string, args: string[]) => {
      expect(command).not.toMatch(/taskkill/);
      const lowerCmd = String(command).toLowerCase();
      const index = args.indexOf('-m');
      const moduleName =
        lowerCmd.endsWith('.exe') && !lowerCmd.endsWith('python.exe')
          ? command
          : index >= 0
            ? args[index + 1]
            : args[4];
      const child = new Child(7000 + spawned.length, moduleName);
      spawned.push(child);
      return child;
    });
    mocks.contain.mockImplementation((target: Child) => ({
      ready: Promise.resolve(),
      stop: vi.fn(
        () =>
          new Promise<void>((resolve, reject) => {
            const process = new EventEmitter();
            process.once('exit', () => resolve());
            process.once('error', reject);
            killers.push({ target, process });
            if (!holdKill) globalThis.queueMicrotask(finishKillers);
          })
      ),
    }));
    module = await import('./solverProcess');
  });

  afterEach(async () => {
    holdKill = false;
    const stopped = module?.stopSolverService();
    finishKillers();
    await stopped;
    vi.useRealTimers();
    vi.unstubAllEnvs();
  });

  it('reports no ownership and spawns nothing when only inspecting exit state', () => {
    expect(module.ownedSolverBackends()).toEqual([]);
    expect(module.ownedSolverBackends()).toEqual([]);
    expect(mocks.spawn).not.toHaveBeenCalled();
  });

  it('lets each setup check bind its own local compute port and reuses its ready service', async () => {
    mocks.preprocessing = true;
    mocks.setupPreview = true;
    const starting = module.startSolverService();
    await flush();
    const args = mocks.spawn.mock.calls[0][1] as string[];
    expect(args[args.indexOf('--port') + 1]).toBe('0');
    spawned[0].ready();
    expect(process.env.SOLVER_API_URL).toBe('http://127.0.0.1:18788');
    spawned[0].ready(51423);
    await starting;
    expect(process.env.SOLVER_API_URL).toBe('http://127.0.0.1:51423');
    await module.startSolverService();
    expect(spawned).toHaveLength(1);
  });

  it('starts the application gateway without an MPM engine in the preprocessing edition', async () => {
    mocks.preprocessing = true;
    const starting = module.startSolverService();
    await flush();
    expect(spawned.map((child) => child.module)).toEqual(['tianix_compute.server']);
    spawned[0].ready();
    await starting;
    expect(module.ownedSolverBackends()).toEqual(['compute']);
  });

  it('shares in-flight startup and reuses both healthy owned children', async () => {
    const first = module.startSolverService();
    const second = module.startSolverService();
    expect(spawned).toHaveLength(1);
    expect(module.ownedSolverBackends()).toEqual([]);
    spawned[0].ready();
    await flush();
    expect(spawned).toHaveLength(2);
    expect(module.ownedSolverBackends()).toEqual(['mpm']);
    spawned[1].ready();
    await Promise.all([first, second]);
    expect(module.ownedSolverBackends()).toEqual(['mpm', 'compute']);
    await module.startSolverService();
    expect(spawned).toHaveLength(2);
  });

  it('launches only the verified unified solver capsule while retaining the existing service database', async () => {
    await startBoth();
    const [cmd, args] = mocks.spawn.mock.calls[0] as [string, string[]];
    expect(cmd).toBe('C:/owned-runtime/unified-solver/mpm-solver.exe');
    expect(args).toEqual([
      'serve',
      '--root',
      path.join('C:/existing-mpm-state', 'service'),
      '--port',
      '18789',
      '--token-env',
      'TIANIX_MPM_UPSTREAM_KEY',
    ]);
    expect(args.join(' ')).not.toMatch(/mpm-launcher\.py|solver-bundles|solvers[\\/]|mpm-2\.[01]\.0/);
    expect(args.join(' ')).not.toContain('tianix_solver_api');
    expect(args).not.toContain('--local-development');
  });

  it('starts tianix_compute.server without attempting mpm-launcher.py when non-preprocessing and unifiedSolverLauncher is missing', async () => {
    mocks.preprocessing = false;
    mocks.unifiedSolverLauncher = null;
    vi.stubEnv('VITEST', '');
    mocks.resolveAvailableLoopbackPort.mockImplementation(async (preferred: number) => {
      if (preferred === 18789) return 48789;
      if (preferred === 18788) return 48788;
      return preferred;
    });

    const starting = module.startSolverService();
    await flush();
    expect(spawned.map((child) => child.module)).toEqual(['tianix_compute.server']);
    const [computeCmd, computeArgs] = mocks.spawn.mock.calls[0] as [string, string[]];
    expect(computeCmd).toBe('C:/owned-runtime/python.exe');
    expect(computeArgs.join(' ')).not.toContain('mpm-launcher.py');
    expect(computeArgs[computeArgs.indexOf('--port') + 1]).toBe('48788');
    expect(computeArgs[computeArgs.indexOf('--upstream') + 1]).toBe('http://127.0.0.1:48789');

    spawned[0].ready(48788);
    await starting;
    expect(module.ownedSolverBackends()).toEqual(['compute']);
  });

  it('launches explicit opt-in Python development solver source (main.py) via PARTICRAFT_UNIFIED_PYTHON', async () => {
    mocks.unifiedSolverLauncher = 'C:/dev/unified-mpm-solver/main.py';
    vi.stubEnv('PARTICRAFT_UNIFIED_PYTHON', 'C:/Python313/python.exe');
    vi.stubEnv('TIANIX_MPM_UPSTREAM_KEY', 'dev-source-upstream-key');

    await startBoth();
    const [pyCmd, pyArgs, pyOpts] = mocks.spawn.mock.calls[0] as [
      string,
      string[],
      { env: Record<string, string | undefined> },
    ];
    expect(pyCmd).toBe('C:/Python313/python.exe');
    expect(pyArgs).toEqual([
      '-I',
      '-u',
      '-X',
      'utf8',
      'C:/dev/unified-mpm-solver/main.py',
      'serve',
      '--root',
      path.join('C:/existing-mpm-state', 'service'),
      '--port',
      '18789',
      '--token-env',
      'TIANIX_MPM_UPSTREAM_KEY',
    ]);
    expect(pyOpts.env.TIANIX_MPM_UPSTREAM_KEY).toBe('dev-source-upstream-key');
    expect(module.ownedSolverBackends()).toEqual(['mpm', 'compute']);
  });

  it('does not accept a legacy service banner as new protocol readiness', async () => {
    const starting = module.startSolverService();
    const rejected = expect(starting).rejects.toThrow('停止');
    spawned[0].stdout.write(JSON.stringify({ service: 'tianix-solver-api' }) + '\n');
    await flush();
    expect(module.ownedSolverBackends()).toEqual([]);
    expect(spawned).toHaveLength(1);
    await module.stopSolverService();
    await rejected;
  });

  it('does not pass model credentials to solver or gateway processes', async () => {
    vi.stubEnv('OPENAI_API_KEY', 'model-secret');
    vi.stubEnv('MPM_STUDIO_BRIDGE_TOKEN', 'bridge-secret');
    vi.stubEnv('SOLVER_API_KEY', 'gateway-private-key');
    vi.stubEnv('TIANIX_MPM_UPSTREAM_KEY', 'upstream-private-key');
    await startBoth();
    const numerical = mocks.spawn.mock.calls[0][2].env;
    const gateway = mocks.spawn.mock.calls[1][2].env;
    expect(numerical.OPENAI_API_KEY).toBeUndefined();
    expect(numerical.MPM_STUDIO_BRIDGE_TOKEN).toBeUndefined();
    expect(numerical.SOLVER_API_KEY).toBeUndefined();
    expect(numerical.TIANIX_MPM_UPSTREAM_KEY).toBe('upstream-private-key');
    expect(gateway.OPENAI_API_KEY).toBeUndefined();
    expect(gateway.MPM_STUDIO_BRIDGE_TOKEN).toBeUndefined();
    expect(gateway.SOLVER_API_KEY).toBe('gateway-private-key');
    expect(gateway.TIANIX_MPM_UPSTREAM_KEY).toBe('upstream-private-key');
  });

  it('owns only compute for an externally supplied MPM URL and kills only that child', async () => {
    vi.stubEnv('TIANIX_SOLVER_URL', 'http://127.0.0.1:29999');
    const starting = module.startSolverService();
    expect(spawned.map((child) => child.module)).toEqual(['tianix_compute.server']);
    spawned[0].ready();
    await starting;
    expect(module.ownedSolverBackends()).toEqual(['compute']);
    await module.stopSolverService();
    if (process.platform === 'win32') {
      expect(mocks.contain).toHaveBeenCalledTimes(1);
      expect(mocks.contain.mock.calls[0][0]).toBe(spawned[0]);
      expect(mocks.contain.mock.calls[0][1]).toMatchObject({
        executable: 'C:/owned-runtime/python.exe',
        pythonPath: 'C:/owned-runtime/python.exe',
        runtimeRoot: 'C:/owned-runtime',
      });
    }
    expect(module.ownedSolverBackends()).toEqual([]);
  });

  it('does not own a child that failed to bind and can retry without killing an external endpoint', async () => {
    const starting = module.startSolverService();
    mocks.resolveAvailableLoopbackPort.mockResolvedValueOnce(49222);
    spawned[0].stderr.write('OSError: address already in use\n');
    spawned[0].exit(1);
    await vi.waitFor(() => expect(spawned).toHaveLength(2));
    expect(module.ownedSolverBackends()).toEqual([]);
    expect(
      mocks.spawn.mock.calls.filter(([command]) => String(command).endsWith('taskkill.exe'))
    ).toHaveLength(0);
    await startBoth();
    await starting;
    expect(spawned).toHaveLength(3);
    expect(module.ownedSolverBackends()).toEqual(['mpm', 'compute']);
  });

  it('restarts compute after a post-ready crash while reusing healthy MPM', async () => {
    await startBoth();
    spawned[1].exit(2);
    expect(module.ownedSolverBackends()).toEqual(['mpm']);
    const restarting = module.startSolverService();
    await flush();
    expect(spawned.map((child) => child.module)).toEqual([
      expect.stringMatching(/mpm-solver\.exe$/),
      'tianix_compute.server',
      'tianix_compute.server',
    ]);
    spawned[2].ready();
    await restarting;
    expect(module.ownedSolverBackends()).toEqual(['mpm', 'compute']);
  });

  it('restarts MPM after its crash without double-starting healthy compute', async () => {
    await startBoth();
    spawned[0].exit(1);
    const restarting = module.startSolverService();
    await flush();
    spawned[2].ready();
    await restarting;
    expect(spawned.map((child) => child.module)).toEqual([
      expect.stringMatching(/mpm-solver\.exe$/),
      'tianix_compute.server',
      expect.stringMatching(/mpm-solver\.exe$/),
    ]);
  });

  it('keeps ready solvers and ownership when diagnostic log I/O fails', async () => {
    await startBoth();
    const before = mocks.spawn.mock.calls.length;
    const stream = mocks.log.mock.results[0].value as Writable;
    const draining = vi.spyOn(spawned[0].stderr, 'resume');
    stream.emit('error', new Error('disk full'));
    spawned[0].stdout.write('still calculating\n');
    spawned[0].stderr.write('continuing diagnostics\n');
    expect(draining).toHaveBeenCalled();
    expect(spawned[0].stderr.readableFlowing).toBe(true);
    expect(module.ownedSolverBackends()).toEqual(['mpm', 'compute']);
    expect(mocks.spawn).toHaveBeenCalledTimes(before);
    expect(spawned[0].kill).not.toHaveBeenCalled();
    await module.startSolverService();
    expect(spawned).toHaveLength(2);
  });

  it('does not kill a ready process for a non-exit child operational error', async () => {
    await startBoth();
    const before = mocks.spawn.mock.calls.length;
    spawned[0].emit('error', new Error('failed IPC operation'));
    expect(module.ownedSolverBackends()).toEqual(['mpm', 'compute']);
    expect(mocks.spawn).toHaveBeenCalledTimes(before);
    expect(spawned[0].kill).not.toHaveBeenCalled();
    spawned[0].exit(3);
    expect(module.ownedSolverBackends()).toEqual(['compute']);
  });

  it('clears a failed spawn promise and allows a corrected next startup', async () => {
    const starting = module.startSolverService();
    const rejected = expect(starting).rejects.toThrow('ENOENT');
    spawned[0].pid = undefined;
    spawned[0].emit('error', new Error('ENOENT'));
    await rejected;
    expect(module.ownedSolverBackends()).toEqual([]);
    await startBoth();
    expect(spawned).toHaveLength(3);
  });

  it('waits for failed-child cleanup before two concurrent callers retry', async () => {
    holdKill = true;
    const starting = module.startSolverService();
    const rejected = expect(starting).rejects.toThrow('owned child failed');
    spawned[0].emit('error', new Error('owned child failed'));
    await rejected;
    const first = module.startSolverService();
    const second = module.startSolverService();
    await flush();
    expect(spawned).toHaveLength(1);
    finishKillers();
    await flush();
    expect(spawned).toHaveLength(2);
    spawned[1].ready();
    await flush();
    expect(spawned).toHaveLength(3);
    spawned[2].ready();
    await Promise.all([first, second]);
  });

  it('does not let the ready await continuation spawn compute after stop', async () => {
    holdKill = true;
    const starting = module.startSolverService();
    const rejected = expect(starting).rejects.toThrow('停止');
    spawned[0].ready();
    const stopped = module.stopSolverService();
    await flush();
    expect(module.ownedSolverBackends()).toEqual([]);
    await rejected;
    expect(spawned).toHaveLength(1);
    await expect(module.startSolverService()).rejects.toThrow('停止');
    finishKillers();
    await stopped;
    expect(spawned).toHaveLength(1);
  });

  it('never double-spawns when its own failed child could not be terminated', async () => {
    holdKill = true;
    const starting = module.startSolverService();
    const rejected = expect(starting).rejects.toThrow('startup operation failed');
    spawned[0].emit('error', new Error('startup operation failed'));
    await rejected;
    await flush();
    const failedKiller = killers.shift()!;
    failedKiller.process.emit('error', new Error('termination denied'));
    await expect(module.startSolverService()).rejects.toThrow('termination denied');
    expect(spawned).toHaveLength(1);
    expect(module.ownedSolverBackends()).toEqual([]);
  });

  it('retains exact child identity after a denied stop instead of double-spawning later', async () => {
    await startBoth();
    holdKill = true;
    const stopped = module.stopSolverService();
    await flush();
    for (const killer of killers.splice(0)) {
      killer.process.emit('error', new Error('termination denied'));
    }
    await expect(stopped).rejects.toThrow('退出未全部确认');
    expect(module.ownedSolverBackends()).toEqual([]);
    await expect(module.startSolverService()).rejects.toThrow('尚未停止');
    expect(spawned).toHaveLength(2);
    spawned[0].exit(0);
    spawned[1].exit(0);
    const retried = module.stopSolverService();
    await flush();
    finishKillers();
    await retried;
    await startBoth();
    expect(spawned).toHaveLength(4);
  });

  it('observes independent failed-start cleanup rejection before a later retry', async () => {
    holdKill = true;
    const unhandled: unknown[] = [];
    const observe = (reason: unknown) => {
      unhandled.push(reason);
    };
    process.on('unhandledRejection', observe);
    try {
      const starting = module.startSolverService();
      const rejected = expect(starting).rejects.toThrow('startup operation failed');
      spawned[0].emit('error', new Error('startup operation failed'));
      await rejected;
      await flush();
      killers.shift()!.process.emit('error', new Error('termination denied'));
      await new Promise((resolve) => globalThis.setImmediate(resolve));
      expect(unhandled).toEqual([]);
      await expect(module.startSolverService()).rejects.toThrow('termination denied');
      expect(spawned).toHaveLength(1);
    } finally {
      process.off('unhandledRejection', observe);
    }
  });

  it('still waits for the retained child exit after a whole-job receipt', async () => {
    vi.useFakeTimers();
    await startBoth();
    holdKill = true;
    const stopped = module.stopSolverService();
    const rejected = expect(stopped).rejects.toThrow('退出未全部确认');
    await flush();
    for (const killer of killers.splice(0)) killer.process.emit('exit', 0);
    await vi.advanceTimersByTimeAsync(4999);
    expect(spawned.every((child) => child.exitCode === null)).toBe(true);
    await vi.advanceTimersByTimeAsync(1);
    await rejected;
    expect(spawned).toHaveLength(2);
    spawned.forEach((child) => child.exit(0));
  });

  it('cancels pending startup on stop and does not accept a late readiness line', async () => {
    holdKill = true;
    const starting = module.startSolverService();
    const rejected = expect(starting).rejects.toThrow('停止');
    const firstStop = module.stopSolverService();
    const secondStop = module.stopSolverService();
    expect(firstStop).toBe(secondStop);
    spawned[0].ready();
    await rejected;
    expect(module.ownedSolverBackends()).toEqual([]);
    finishKillers();
    await firstStop;
    await startBoth();
    expect(spawned).toHaveLength(3);
  });

  it('recovers from a readiness timeout instead of caching the rejection forever', async () => {
    vi.useFakeTimers();
    const starting = module.startSolverService();
    const rejected = expect(starting).rejects.toThrow('超时');
    await vi.advanceTimersByTimeAsync(module.SOLVER_STARTUP_TIMEOUT_MS);
    await rejected;
    expect(module.ownedSolverBackends()).toEqual([]);
    await startBoth();
    expect(spawned).toHaveLength(3);
  });

  it('restarts MPM while preserving healthy compute via restartMpmService', async () => {
    await startBoth();
    expect(spawned).toHaveLength(2);
    const restarting = module.restartMpmService();
    await flush();
    expect(spawned).toHaveLength(3);
    spawned.at(-1)!.ready();
    await restarting;
    expect(module.ownedSolverBackends()).toEqual(['mpm', 'compute']);
  });

  it('passes a custom MPM storage directory without moving the token or gateway state', async () => {
    const storage = 'E:/PartiCraft QA data/mpm-service';
    vi.stubEnv('TIANIX_MPM_STORAGE_DIR', storage);
    await startBoth();
    const mpm = mocks.spawn.mock.calls[0][1] as string[];
    const compute = mocks.spawn.mock.calls[1][1] as string[];
    expect(mpm[mpm.indexOf('--root') + 1]).toBe(storage);
    expect(mpm[mpm.indexOf('--token-env') + 1]).toBe('TIANIX_MPM_UPSTREAM_KEY');
    expect(compute[compute.indexOf('--state-dir') + 1]).toBe(path.join('C:/owned-data', 'compute'));
    expect(mocks.log.mock.calls.map(([name]) => name)).toEqual([
      path.join('C:/owned-data', 'logs', 'mpm-unified-engine.log'),
      path.join('C:/owned-data', 'logs', 'tianix-compute.log'),
    ]);
    await module.startSolverService();
    expect(spawned).toHaveLength(2);
  });

  it('diagnoses a changed storage instead of reusing or stopping healthy owned services', async () => {
    await startBoth();
    vi.stubEnv('TIANIX_MPM_STORAGE_DIR', 'E:/PartiCraft QA data/mpm-service');
    await expect(module.startSolverService()).rejects.toThrow('启动配置已变更');
    expect(spawned).toHaveLength(2);
    expect(module.ownedSolverBackends()).toEqual(['mpm', 'compute']);
    expect(spawned.every((child) => child.kill.mock.calls.length === 0)).toBe(true);
    expect(
      mocks.spawn.mock.calls.some(([command]) => String(command).endsWith('taskkill.exe'))
    ).toBe(false);
    vi.stubEnv('TIANIX_MPM_STORAGE_DIR', undefined);
    await module.startSolverService();
    expect(spawned).toHaveLength(2);
  });

  it('does not share in-flight startup when a second caller requests different storage', async () => {
    const original = module.startSolverService();
    vi.stubEnv('TIANIX_MPM_STORAGE_DIR', 'E:/different-storage');
    const second = module.startSolverService().then(
      () => undefined,
      (error) => error
    );
    expect(spawned).toHaveLength(1);
    spawned[0].ready();
    await flush();
    spawned[1].ready();
    await original;
    expect(await second).toBeInstanceOf(Error);
    expect((await second).message).toContain('启动配置已变更');
    expect(module.ownedSolverBackends()).toEqual(['mpm', 'compute']);
    expect(spawned).toHaveLength(2);
  });

  it('uses changed storage after the existing explicit stop has completed', async () => {
    await startBoth();
    await module.stopSolverService();
    vi.stubEnv('TIANIX_MPM_STORAGE_DIR', 'E:/PartiCraft QA data/mpm-service');
    await startBoth();
    const mpm = mocks.spawn.mock.calls.find(
      ([command, args]) =>
        !String(command).endsWith('taskkill.exe') &&
        args.includes('E:/PartiCraft QA data/mpm-service')
    );
    expect(mpm).toBeDefined();
    expect(spawned).toHaveLength(4);
    expect(module.ownedSolverBackends()).toEqual(['mpm', 'compute']);
  });

  it('leaves externally supplied MPM ownership alone even when storage is configured', async () => {
    vi.stubEnv('TIANIX_SOLVER_URL', 'http://127.0.0.1:29999');
    vi.stubEnv('TIANIX_MPM_STORAGE_DIR', 'E:/not-used-for-external');
    const starting = module.startSolverService();
    expect(spawned.map((child) => child.module)).toEqual(['tianix_compute.server']);
    spawned[0].ready();
    await starting;
    expect(mocks.spawn.mock.calls[0][1]).not.toContain('--storage');
    expect(module.ownedSolverBackends()).toEqual(['compute']);
  });

  it('does not expose a readiness banner until exact process containment is confirmed', async () => {
    let confirm!: () => void;
    const ready = new Promise<void>((resolve) => {
      confirm = resolve;
    });
    mocks.contain.mockImplementationOnce(() => ({ ready, stop: vi.fn() }));
    const starting = module.startSolverService();
    spawned[0].ready();
    await flush();
    expect(module.ownedSolverBackends()).toEqual([]);
    expect(spawned).toHaveLength(1);
    confirm();
    await flush();
    expect(module.ownedSolverBackends()).toEqual(['mpm']);
    spawned[1].ready();
    await starting;
    // Finish the first mock's retained root too; its job receipt alone is
    // intentionally insufficient for the child-handle acknowledgement.
    spawned[0].exit();
  });

  it('cancels startup rather than exposing an uncontained process after guard failure', async () => {
    mocks.contain.mockImplementationOnce(() => ({
      ready: Promise.reject(new Error('ownership denied')),
      stop: vi.fn(),
    }));
    const starting = module.startSolverService();
    spawned[0].ready();
    await expect(starting).rejects.toThrow('ownership denied');
    await flush();
    expect(module.ownedSolverBackends()).toEqual([]);
    expect(spawned).toHaveLength(1);
    expect(spawned[0].kill).toHaveBeenCalledWith('SIGKILL');
  });

  it('retains a crashed root job until its surviving workers are confirmed stopped', async () => {
    await startBoth();
    holdKill = true;
    spawned[0].exit(2);
    await flush();
    expect(killers).toHaveLength(1);
    const stopped = module.stopSolverService();
    let complete = false;
    void stopped.then(() => {
      complete = true;
    });
    await flush();
    const compute = killers.findIndex((killer) => killer.target === spawned[1]);
    const [finished] = killers.splice(compute, 1);
    finished.target.exit();
    finished.process.emit('exit', 0);
    await flush();
    expect(complete).toBe(false);
    finishKillers();
    await stopped;
    expect(complete).toBe(true);
  });

  it('retains and retries a failed whole-job stop even after the root already exited', async () => {
    await startBoth();
    holdKill = true;
    const stopped = module.stopSolverService();
    const refused = expect(stopped).rejects.toThrow('PID 7000');
    await flush();
    spawned[0].exit(2);
    const failed = killers.shift()!;
    failed.process.emit('error', new Error('workers still active'));
    finishKillers();
    await refused;
    await expect(module.startSolverService()).rejects.toThrow('尚未停止');
    const retry = module.stopSolverService();
    await flush();
    expect(killers).toHaveLength(1);
    expect(killers[0].target).toBe(spawned[0]);
    finishKillers();
    await retry;
  });

  it('accepts a late real child exit on explicit retry without sending another signal', async () => {
    vi.useFakeTimers();
    await startBoth();
    holdKill = true;
    const stopped = module.stopSolverService();
    const refused = expect(stopped).rejects.toThrow('退出未全部确认');
    await flush();
    for (const killer of killers.splice(0)) killer.process.emit('exit', 0);
    await vi.advanceTimersByTimeAsync(5000);
    await refused;
    spawned.forEach((child) => child.exit());
    const retry = module.stopSolverService();
    await flush();
    finishKillers();
    await retry;
    expect(spawned.every((child) => !child.kill.mock.calls.length)).toBe(true);
  });

  it('launches bundled native unified solver binary with --token-env and accepts event=ready', async () => {
    mocks.unifiedSolverLauncher = 'C:/owned-runtime/unified-solver/particraft-solver-engine.exe';
    vi.stubEnv('TIANIX_MPM_UPSTREAM_KEY', 'secret-upstream-token');
    const starting = module.startSolverService();
    await flush();
    expect(mocks.spawn).toHaveBeenCalledTimes(1);
    const [exeCmd, exeArgs, exeOpts] = mocks.spawn.mock.calls[0];
    expect(exeCmd).toBe('C:/owned-runtime/unified-solver/particraft-solver-engine.exe');
    expect(exeArgs).toEqual([
      'serve',
      '--root',
      path.join('C:/existing-mpm-state', 'service'),
      '--port',
      '18789',
      '--token-env',
      'TIANIX_MPM_UPSTREAM_KEY',
    ]);
    expect(exeOpts.env.TIANIX_MPM_UPSTREAM_KEY).toBe('secret-upstream-token');
    spawned[0].stdout.write(JSON.stringify({ event: 'ready', url: 'http://127.0.0.1:18789' }) + '\n');
    await flush();
    spawned[1].ready(18788);
    await starting;
    expect(module.ownedSolverBackends()).toEqual(['mpm', 'compute']);
  });

  it('coalesces concurrent startSolverService calls across async port probes without config collision', async () => {
    vi.stubEnv('VITEST', '');
    const probed: number[] = [];
    const gates: Array<() => void> = [];
    mocks.resolveAvailableLoopbackPort.mockImplementation((preferred: number) => {
      probed.push(preferred);
      // If a duplicate probe ever fires for the same port, return a conflicting random port
      // to reproduce the real-world race where caller #2 sees caller #1's bound socket.
      const seenCount = probed.filter((port) => port === preferred).length;
      const resolvedPort = seenCount === 1 ? preferred : preferred + 1000;
      return new Promise<number>((resolve) => {
        gates.push(() => resolve(resolvedPort));
      });
    });

    const first = module.startSolverService();
    const second = module.startSolverService();
    await flush();
    expect(probed).toEqual([18789]);
    expect(gates).toHaveLength(1);

    gates.shift()!();
    await flush();
    expect(spawned).toHaveLength(1);
    spawned[0].ready();
    await flush();

    expect(probed).toEqual([18789, 18788]);
    expect(gates).toHaveLength(1);
    gates.shift()!();
    await flush();
    expect(spawned).toHaveLength(2);
    spawned[1].ready();

    await Promise.all([first, second]);
    expect(process.env.TIANIX_MPM_UPSTREAM).toBe('http://127.0.0.1:18789');
    expect(process.env.SOLVER_API_URL).toBe('http://127.0.0.1:18788');
    expect(module.ownedSolverBackends()).toEqual(['mpm', 'compute']);

    // Subsequent calls while both services are healthy must never re-probe or mutate ports.
    await module.startSolverService();
    expect(probed).toEqual([18789, 18788]);
    expect(spawned).toHaveLength(2);
  });

  it('formats decimal + unsigned 32-bit hex exit code (0xC0000005) and redacted log tail on solver crash', async () => {
    vi.stubEnv('TIANIX_MPM_UPSTREAM_KEY', 'super-secret-upstream-token');
    const starting = module.startSolverService();
    let caught: Error | undefined;
    const capture = starting.catch((err) => {
      caught = err as Error;
    });
    spawned[0].stderr.write(
      'Fatal access violation token=super-secret-upstream-token Bearer abcdef123456\n' +
        'cuLaunchKernel failed in implicit_mpm_step\n'
    );
    spawned[0].exit(-1073741819);
    await capture;

    expect(caught).toBeInstanceOf(Error);
    expect(caught!.message).toContain('-1073741819');
    expect(caught!.message).toContain('0xC0000005');
    expect(caught!.message).toContain('cuLaunchKernel failed in implicit_mpm_step');
    expect(caught!.message).toContain('[REDACTED]');
    expect(caught!.message).not.toContain('super-secret-upstream-token');
    expect(caught!.message).not.toContain('abcdef123456');
  });

  it('injects PARTICRAFT_SHARED_CUDA_DIR into managed local solver engine and compute child processes', async () => {
    vi.stubEnv('PARTICRAFT_SHARED_CUDA_DIR', undefined);
    mocks.unifiedSolverLauncher = 'C:/owned-runtime/unified-solver/particraft-solver-engine.exe';
    await startBoth();

    expect(mocks.spawn).toHaveBeenCalledTimes(2);
    const [, , mpmOpts] = mocks.spawn.mock.calls[0];
    const [, , computeOpts] = mocks.spawn.mock.calls[1];
    expect(mpmOpts.env.PARTICRAFT_SHARED_CUDA_DIR).toBe('C:/user/appData/Tianix/shared-cuda');
    expect(computeOpts.env.PARTICRAFT_SHARED_CUDA_DIR).toBe('C:/user/appData/Tianix/shared-cuda');
  });

  it('spawns closed-source mpm-solver.exe directly with windowsHide and sanitized NO_PROXY', async () => {
    mocks.unifiedSolverLauncher = 'C:/owned-runtime/unified-solver/mpm-solver.exe';
    vi.stubEnv('NO_PROXY', '<local>;localhost;127.*');
    vi.stubEnv('TIANIX_MPM_UPSTREAM_KEY', 'capsule-secret-token');

    const starting = module.startSolverService();
    await flush();
    const [exeCmd, exeArgs, exeOpts] = mocks.spawn.mock.calls[0];
    expect(exeCmd).toBe('C:/owned-runtime/unified-solver/mpm-solver.exe');
    expect(exeCmd).not.toMatch(/python\.exe$/i);
    expect(exeArgs).toEqual([
      'serve',
      '--root',
      path.join('C:/existing-mpm-state', 'service'),
      '--port',
      '18789',
      '--token-env',
      'TIANIX_MPM_UPSTREAM_KEY',
    ]);
    expect(exeOpts.windowsHide).toBe(true);
    expect(exeOpts.env.NO_PROXY).not.toContain('<local>');
    expect(exeOpts.env.NO_PROXY).toContain('127.0.0.1');

    spawned[0].stdout.write(JSON.stringify({ event: 'ready', url: 'http://127.0.0.1:18789' }) + '\n');
    await flush();
    spawned[1].ready(18788);
    await starting;
    expect(module.ownedSolverBackends()).toEqual(['mpm', 'compute']);
  });

  it('retries handoff collisions on both ports with this instance’s credentials', async () => {
    vi.stubEnv('SOLVER_API_KEY', 'instance-compute');
    vi.stubEnv('TIANIX_MPM_UPSTREAM_KEY', 'instance-upstream');
    mocks.resolveAvailableLoopbackPort.mockResolvedValueOnce(49812).mockResolvedValueOnce(49813);
    const starting = module.startSolverService();
    await flush();
    spawned[0].stderr.write('EADDRINUSE');
    spawned[0].exit(1);
    await vi.waitFor(() => expect(spawned).toHaveLength(2));
    expect(module.ownedSolverBackends()).toEqual([]);
    expect(process.env.TIANIX_MPM_UPSTREAM).toBe('http://127.0.0.1:49812');
    spawned[1].ready();
    await vi.waitFor(() => expect(spawned).toHaveLength(3));
    const duringHandoff = module.ensureSolverPortsReady();
    await flush();
    spawned[2].stdout.write('OSError: [WinError 10048]');
    spawned[2].exit(1);
    await vi.waitFor(() => expect(spawned).toHaveLength(4));
    const [, args, options] = mocks.spawn.mock.calls[3];
    expect(args[args.indexOf('--port') + 1]).toBe('49813');
    expect(args[args.indexOf('--upstream') + 1]).toBe('http://127.0.0.1:49812');
    expect(options.env).toMatchObject({
      SOLVER_API_KEY: 'instance-compute', SOLVER_API_URL: 'http://127.0.0.1:49813',
      TIANIX_MPM_UPSTREAM_KEY: 'instance-upstream',
    });
    spawned[3].ready(49813);
    await starting;
    expect(await duringHandoff).toMatchObject({ solverApiUrl: 'http://127.0.0.1:49813' });
    expect(module.ownedSolverBackends()).toEqual(['mpm', 'compute']);
  });

  it('pre-resolves conflict-free ports via ensureSolverPortsReady before slow MPM boot and avoids port collision', async () => {
    vi.stubEnv('VITEST', '');
    vi.stubEnv('SOLVER_API_KEY', 'instance-b-unique-key');
    const probed: number[] = [];
    mocks.resolveAvailableLoopbackPort.mockImplementation(async (preferred: number) => {
      probed.push(preferred);
      if (preferred === 18789) return 49101;
      // Simulate first compute fallback colliding with MPM port 49101, then succeeding with 49102.
      if (preferred === 18788) return 49101;
      return 49102;
    });

    // Simulate app startup where startSolverService begins booting slow MPM, while
    // first window awaits ensureSolverPortsReady() before spawning independent Agent.
    const starting = module.startSolverService();
    const ports = await module.ensureSolverPortsReady();
    expect(ports.mpmUpstreamUrl).toBe('http://127.0.0.1:49101');
    expect(ports.solverApiUrl).toBe('http://127.0.0.1:49102');
    expect(process.env.TIANIX_MPM_UPSTREAM).toBe('http://127.0.0.1:49101');
    expect(process.env.SOLVER_API_URL).toBe('http://127.0.0.1:49102');
    expect(probed).toEqual([18789, 18788, 0]);

    // MPM is still booting; once it finishes, compute must reuse 49102 without re-probing.
    await flush();
    expect(spawned).toHaveLength(1);
    spawned[0].ready();
    await flush();
    expect(spawned).toHaveLength(2);
    const computeArgs = mocks.spawn.mock.calls[1][1] as string[];
    const computeEnv = mocks.spawn.mock.calls[1][2].env as Record<string, string | undefined>;
    expect(computeArgs[computeArgs.indexOf('--port') + 1]).toBe('49102');
    expect(computeArgs[computeArgs.indexOf('--upstream') + 1]).toBe('http://127.0.0.1:49101');
    expect(computeEnv.SOLVER_API_KEY).toBe('instance-b-unique-key');
    expect(probed).toEqual([18789, 18788, 0]);

    spawned[1].ready();
    await starting;
    expect(module.ownedSolverBackends()).toEqual(['mpm', 'compute']);
  });
});
