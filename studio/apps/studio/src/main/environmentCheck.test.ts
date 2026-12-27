import { afterEach, expect, it, vi } from 'vitest';
import { checkEnvironment, getCudaSetup, startCudaSetup } from './environmentCheck';

const mock = vi.hoisted(() => ({
  launcher: '',
  taskJson: 'null',
  fetchLoopback: vi.fn(),
  restartMpmService: vi.fn().mockResolvedValue(undefined),
  exec: vi.fn((_file: string, _args: string[], _options: { env: NodeJS.ProcessEnv }) =>
    Object.assign(Promise.resolve({ stdout: '{"status":"ready"}' }), { child: {} })
  ),
}));

vi.mock('node:child_process', () => ({
  default: {
    execFile: Object.assign(vi.fn(), { [Symbol.for('nodejs.util.promisify.custom')]: mock.exec }),
  },
}));
vi.mock('node:fs', () => ({
  default: { existsSync: () => true, readFileSync: () => mock.taskJson },
}));
vi.mock('../proxy', () => ({ fetchLoopback: mock.fetchLoopback }));
vi.mock('../tianix/solverProcess', () => ({ restartMpmService: mock.restartMpmService }));
vi.mock('./gpuConfig', () => ({
  collectSystemGpuAdapters: async () => [],
  getActiveStartupBackend: () => 'auto',
  getGpuRenderState: () => ({}),
}));
vi.mock('../tianix/bootstrap', () => ({
  get unifiedSolverLauncher() {
    return mock.launcher;
  },
  pythonPath: 'python.exe',
  resolveSharedCudaDir: () => 'shared',
  runtimeRoot: 'runtime',
  dataRoot: 'data',
  projectsRoot: 'projects',
  independentCad: false,
  preprocessingOnly: false,
}));

const originalEnv = process.env;
afterEach(() => {
  process.env = originalEnv;
  mock.taskJson = 'null';
  mock.exec.mockClear();
  mock.fetchLoopback.mockReset();
  mock.restartMpmService.mockReset().mockResolvedValue(undefined);
});

const key = 'PARTICRAFT_RUNTIME_CACHE_DIR';
const cache = 'F:\\Private Cache\\runtime';
it.each([
  ['中文安装', 'solver.EXE', 'PartiCraft_Runtime_Cache_Dir', cache],
  ['ASCII', 'solver.exe', key, cache],
  ['中文安装', 'solver.exe', '', undefined],
  ['中文安装', 'solver.py', key, undefined],
] as const)('limits the runtime override for %s/%s (%s)', async (root, file, name, expected) => {
  mock.launcher = root + '/' + file;
  const dirs = { TEMP: root, TMP: root, LOCALAPPDATA: root };
  process.env = {
    ...dirs,
    ...(name ? { [name]: cache } : {}),
    PARTICRAFT_EBN_CACHE_DIR: 'ebn',
    TIANIX_SOLVER_KEY: 'secret',
    UNRELATED: 'unrelated',
  };
  expect((await checkEnvironment()).solver).toBe('ready');
  startCudaSetup();

  const calls = mock.exec.mock.calls;
  expect(calls).toHaveLength(4);
  expect(calls.some(([, args]) => args.includes('inspect'))).toBe(true);
  expect(calls.some(([, args]) => args.includes('configure'))).toBe(true);
  const probes = calls.filter(([, args]) => args.includes('--check-cuda'));
  expect(probes).toHaveLength(1);
  if (file.endsWith('.py')) {
    expect(probes[0][0]).toBe('python.exe');
  } else {
    expect(probes[0].slice(0, 2)).toEqual([mock.launcher, ['--check-cuda']]);
  }
  for (const [runner, args, { env }] of calls) {
    expect(env).toStrictEqual({
      ...dirs,
      PARTICRAFT_SHARED_CUDA_DIR: 'shared',
      ...(args.includes('tianix_solver_mcp.environment_check')
        ? {
            PARTICRAFT_RUNTIME_ROOT: 'runtime',
            TIANIX_DATA_DIR: 'data',
            TIANIX_PROJECTS_DIR: 'projects',
          }
        : {}),
      ...(runner === mock.launcher && expected ? { [key]: expected } : {}),
    });
  }
});

it('awaits mpm restart and loopback compute runtime refresh before exposing completed CUDA state', async () => {
  const order: string[] = [];
  let resolveRestart!: () => void;
  let resolveRefresh!: (value: { ok: boolean; status: number }) => void;
  mock.restartMpmService.mockImplementation(
    () =>
      new Promise<void>((resolve) => {
        order.push('restart:start');
        resolveRestart = () => {
          order.push('restart:done');
          resolve();
        };
      })
  );
  mock.fetchLoopback.mockImplementation(
    () =>
      new Promise<{ ok: boolean; status: number }>((resolve) => {
        order.push('refresh:start');
        resolveRefresh = (res) => {
          order.push('refresh:done');
          resolve(res);
        };
      })
  );
  mock.exec.mockImplementationOnce((_file, args) => {
    const taskId = args[args.length - 1];
    mock.taskJson = JSON.stringify({
      id: taskId,
      state: 'completed',
      phase: 'verifying',
      downloaded: 100,
      total: 100,
      percent: 100,
    });
    return Object.assign(Promise.resolve({ stdout: '' }), { child: {} });
  });

  process.env = {
    ...originalEnv,
    SOLVER_API_URL: 'http://127.0.0.1:18788/',
    SOLVER_API_KEY: 'test-solver-token',
  };

  const started = startCudaSetup();
  await vi.waitFor(() => expect(order).toEqual(['restart:start']));
  // Still reported as running while solver restart and gateway refresh are in flight
  expect(getCudaSetup()?.state).toBe('running');
  expect(mock.fetchLoopback).not.toHaveBeenCalled();

  resolveRestart();
  await vi.waitFor(() => expect(order).toEqual(['restart:start', 'restart:done', 'refresh:start']));
  expect(getCudaSetup()?.state).toBe('running');
  expect(mock.fetchLoopback).toHaveBeenCalledWith(
    'http://127.0.0.1:18788/compute/v1/runtime/refresh',
    expect.objectContaining({
      method: 'POST',
      headers: expect.objectContaining({
        Authorization: 'Bearer test-solver-token',
        'X-API-Key': 'test-solver-token',
      }),
    })
  );

  resolveRefresh({ ok: true, status: 200 });
  await vi.waitFor(() => expect(getCudaSetup()?.state).toBe('completed'));
  expect(getCudaSetup()?.id).toBe(started.id);
});

it('warns without blocking CUDA completion when gateway refresh fails or URL is remote', async () => {
  const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {});
  mock.fetchLoopback.mockRejectedValueOnce(new Error('ECONNREFUSED'));
  mock.exec.mockImplementationOnce((_file, args) => {
    const taskId = args[args.length - 1];
    mock.taskJson = JSON.stringify({
      id: taskId,
      state: 'completed',
      phase: 'verifying',
      downloaded: 100,
      total: 100,
      percent: 100,
    });
    return Object.assign(Promise.resolve({ stdout: '' }), { child: {} });
  });
  process.env = {
    ...originalEnv,
    SOLVER_API_URL: 'http://127.0.0.1:18788',
    SOLVER_API_KEY: 'test-solver-token',
  };

  startCudaSetup();
  await vi.waitFor(() => expect(getCudaSetup()?.state).toBe('completed'));
  expect(warnSpy).toHaveBeenCalled();

  mock.fetchLoopback.mockClear();
  mock.exec.mockImplementationOnce((_file, args) => {
    const taskId = args[args.length - 1];
    mock.taskJson = JSON.stringify({
      id: taskId,
      state: 'completed',
      phase: 'verifying',
      downloaded: 100,
      total: 100,
      percent: 100,
    });
    return Object.assign(Promise.resolve({ stdout: '' }), { child: {} });
  });
  process.env = {
    ...originalEnv,
    SOLVER_API_URL: 'https://remote.example.com:18788',
    SOLVER_API_KEY: 'test-solver-token',
  };

  startCudaSetup();
  await vi.waitFor(() => expect(getCudaSetup()?.state).toBe('completed'));
  expect(mock.fetchLoopback).not.toHaveBeenCalled();
  warnSpy.mockRestore();
});
