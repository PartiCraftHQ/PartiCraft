import { EventEmitter } from 'node:events';
import { mkdtempDisposableSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const mock = vi.hoisted(() => ({
  dir: '',
  gpu: vi.fn(),
  request: vi.fn(),
  abort: vi.fn(),
  bodies: [] as Record<string, unknown>[],
  status: 204,
  detail: vi.fn(),
  list: vi.fn(),
}));
vi.mock('electron', () => ({
  app: {
    getAppPath: () => mock.dir,
    whenReady: () => new Promise(() => {}),
    getPath: () => mock.dir,
    getVersion: () => '2.0.0',
    getLocale: () => 'zh-CN',
    getGPUInfo: mock.gpu,
  },
  net: { request: mock.request },
  ipcMain: { handle: vi.fn() },
}));
vi.mock('../../jobs/jobService', () => ({
  JobService: class {
    list = mock.list;
    detail = mock.detail;
  },
}));
vi.mock('../../jobs/pythonContinuations', () => ({ PythonContinuations: class {} }));
vi.mock('../../tianix/bootstrap', () => ({ dataRoot: '', pythonPath: '' }));
vi.mock('../../tianix/solverProcess', () => ({
  ownedSolverBackends: () => ['mpm'],
  startSolverService: vi.fn(),
}));
vi.mock('../../utils/logger', () => ({ default: {} }));
vi.mock('../configuration', () => ({ getAppUrl: vi.fn() }));
vi.mock('../agentProcess', () => ({ agentServeLeases: {} }));
vi.mock('../projects', () => ({ projectRepository: vi.fn() }));
vi.mock('../windows', () => ({
  getRegularWindows: () => [],
  requireRegularRendererWindow: vi.fn(),
}));

let temp: ReturnType<typeof mkdtempDisposableSync>;
const file = () => path.join(mock.dir, 'telemetry-pulse.json');
const saved = () => JSON.parse(readFileSync(file(), 'utf8'));
const seed = (state: object) => writeFileSync(file(), JSON.stringify(state));
async function launch() {
  vi.resetModules();
  const { telemetryPulse } = await import('../telemetryPulse');
  await telemetryPulse.start();
  return telemetryPulse;
}
const confirmed = () => vi.waitFor(() => expect(saved().installCountReported).toBe(true));

beforeEach(() => {
  temp = mkdtempDisposableSync(path.join(tmpdir(), 'pulse-'));
  mock.dir = temp.path;
  mock.status = 204;
  mock.bodies.length = 0;
  vi.stubEnv('PARTICRAFT_TELEMETRY_URL', undefined);
  mock.gpu.mockResolvedValue({
    gpuDevice: [{ active: true, deviceString: 'NVIDIA GeForce RTX 4070', serial: 'private' }],
  });
  mock.request.mockImplementation(() => {
    const req = Object.assign(new EventEmitter(), {
      setHeader: vi.fn(),
      abort: () => {
        mock.abort();
        req.emit('close');
      },
      end(raw: string) {
        mock.bodies.push(JSON.parse(raw));
        if (!mock.status) return;
        const response = Object.assign(new EventEmitter(), { statusCode: mock.status });
        req.emit('response', response);
        response.emit('end');
        req.emit('close');
      },
    });
    return req;
  });
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllEnvs();
  vi.clearAllMocks();
  temp.remove();
});

it('waits for a boolean choice before requesting anything', async () => {
  seed({ enabled: null, installCountReported: false });
  const pulse = await launch();
  expect(pulse.getEnabled()).toBeNull();
  await expect(pulse.setEnabled('true' as unknown as boolean)).rejects.toThrow();
  pulse.recordSolveCompleted('fluid');
  expect(mock.gpu).not.toHaveBeenCalled();
  expect(mock.request).not.toHaveBeenCalled();
});

it('sends only a bare install count on first decline and never repeats it on restart', async () => {
  const pulse = await launch();
  await pulse.setEnabled(false);
  await confirmed();
  expect(Object.keys(mock.bodies[0])).toEqual(['type']);
  expect(mock.bodies).toEqual([{ type: 'install_only' }]);
  expect(saved()).toEqual({ enabled: false, installCountReported: true });
  mock.request.mockClear();
  const restarted = await launch();
  await restarted.setEnabled(false);
  restarted.recordSolveCompleted('fluid');
  expect(mock.request).not.toHaveBeenCalled();
  expect(mock.gpu).not.toHaveBeenCalled();
});

it('removes the ID on disable, skips a second installation and rotates on re-enable', async () => {
  const pulse = await launch();
  await pulse.setEnabled(true);
  await confirmed();
  const id = saved().anonId;
  expect(id).toMatch(/^[a-f0-9-]{36}$/);
  await pulse.setEnabled(false);
  expect(saved()).toEqual({ enabled: false, installCountReported: true });
  pulse.recordSolveCompleted('contact');
  expect(mock.request).toHaveBeenCalledTimes(1);
  await pulse.setEnabled(true);
  expect(saved().anonId).not.toBe(id);
  expect(mock.bodies.map((b) => b.type)).toEqual(['heartbeat', 'heartbeat']);
});

it('limits the request body to public fields and rejects arbitrary solver metadata', async () => {
  const dirty = { prompt: 'private text', path: '/private/model', solver_mode: 'fluid' };
  seed({ enabled: true, installCountReported: false, anonId: dirty.path, ...dirty });
  const pulse = await launch();
  await confirmed();
  expect(mock.request).toHaveBeenCalledWith({
    method: 'POST',
    url: 'https://particraft-pulse.particraft-8e51f0.workers.dev/v1/telemetry',
    credentials: 'omit',
    redirect: 'error',
  });
  pulse.recordSolveCompleted(dirty);
  pulse.recordSolveCompleted(dirty.path);
  const modes = ['solid_quasistatic', 'solid_dynamic', 'contact', 'coupled', 'fluid', 'udf'];
  modes.forEach((mode) => pulse.recordSolveCompleted(mode));
  await vi.waitFor(() => expect(mock.bodies).toHaveLength(7));
  const fields = {
    anon_id: saved().anonId,
    version: '2.0.0',
    os: process.platform + '-' + process.arch,
    locale: 'zh-CN',
    gpu: 'NVIDIA GeForce RTX 4070',
  };
  expect(fields.anon_id).not.toBe(dirty.path);
  expect(mock.bodies).toStrictEqual([
    { type: 'heartbeat', ...fields },
    ...modes.map((solver_mode) => ({ type: 'solve_completed', ...fields, solver_mode })),
  ]);
});

it('persists six-hour throttling and discards paths in GPU descriptions', async () => {
  mock.gpu.mockResolvedValue({ gpuDevice: [{ deviceString: 'NVIDIA /private/driver' }] });
  await (await launch()).setEnabled(true);
  await confirmed();
  expect(mock.bodies[0].gpu).toBe('unknown');
  await launch();
  expect(mock.request).toHaveBeenCalledTimes(1);
  seed({ ...saved(), lastHeartbeatAt: Date.now() - 6 * 3600_000 });
  await launch();
  expect(mock.request).toHaveBeenCalledTimes(2);
});

it.each(['', 'off'])('disables all sending for endpoint "%s"', async (url) => {
  vi.stubEnv('PARTICRAFT_TELEMETRY_URL', url);
  const pulse = await launch();
  await pulse.setEnabled(false);
  await pulse.setEnabled(true);
  pulse.recordSolveCompleted('contact');
  expect(mock.request).not.toHaveBeenCalled();
  expect(mock.gpu).not.toHaveBeenCalled();
});

it('leaves failed installs unconfirmed and aborts a stalled request after five seconds', async () => {
  vi.stubEnv('PARTICRAFT_TELEMETRY_URL', 'https://example.invalid/test');
  mock.status = 503;
  await (await launch()).setEnabled(false);
  expect(saved().installCountReported).toBe(false);
  expect(mock.request).toHaveBeenCalledWith(
    expect.objectContaining({ url: 'https://example.invalid/test' })
  );
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
  mock.status = 0;
  await launch();
  await vi.advanceTimersByTimeAsync(5000);
  expect(mock.abort).toHaveBeenCalledOnce();
  expect(saved().installCountReported).toBe(false);
});

it('drops an event waiting on GPU discovery when consent is withdrawn', async () => {
  const pulse = await launch();
  await pulse.setEnabled(true);
  await confirmed();
  let finish!: (value: object) => void;
  mock.gpu.mockReturnValueOnce(
    new Promise((resolve) => {
      finish = resolve;
    })
  );
  pulse.recordSolveCompleted('contact');
  await pulse.setEnabled(false);
  finish({});
  await Promise.resolve();
  await Promise.resolve();
  expect(mock.request).toHaveBeenCalledOnce();
});

it('reports a successful local transition once across concurrent monitor refreshes', async () => {
  const pulse = await launch();
  await pulse.setEnabled(true);
  await confirmed();
  const input = path.join(mock.dir, 'snapshot.json');
  const parameters = { name: 'private', mpm: { quasi_static: true } };
  writeFileSync(input, JSON.stringify({ document: { parameters } }));
  mock.detail.mockResolvedValue({ input_path: input });
  const jobs = ['succeeded', 'failed', 'cancelled', 'completed'].map((status, i) => ({
    backend: i === 3 ? 'compute' : 'mpm',
    job_id: String(i),
    status,
  }));
  const { initializeJobs } = await import('../jobs');
  initializeJobs();
  const { monitor } = (await import('../jobs')).jobHost;
  const running = jobs.map((job) => ({ ...job, status: 'running' }));
  mock.list.mockResolvedValue({ jobs: running, total: 4, active_count: 4 });
  await monitor.refresh();
  mock.list.mockImplementation(async (query) => ({
    jobs: query.status === 'active' ? [] : jobs,
    total: query.status === 'active' ? 0 : 4,
    active_count: 0,
  }));
  await Promise.all([monitor.refresh(), monitor.refresh()]);
  await vi.waitFor(() => expect(mock.bodies).toHaveLength(2));
  expect(mock.detail).toHaveBeenCalledOnce();
  expect(mock.bodies[1]).toMatchObject({
    type: 'solve_completed',
    solver_mode: 'solid_quasistatic',
  });
  expect(JSON.stringify(mock.bodies)).not.toContain('private');
});
