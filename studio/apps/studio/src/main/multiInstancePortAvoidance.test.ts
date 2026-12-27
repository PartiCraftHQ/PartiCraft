import { EventEmitter } from 'node:events';
import net from 'node:net';
import { PassThrough, Writable } from 'node:stream';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  spawn: vi.fn(),
  log: vi.fn(),
  contain: vi.fn(),
  stopUnexposedOwnedProcess: vi.fn(),
}));

vi.mock('node:child_process', () => ({
  spawn: mocks.spawn,
  default: { spawn: mocks.spawn },
}));

vi.mock('../ownedProcessJob', () => ({
  containOwnedProcess: mocks.contain,
  stopUnexposedOwnedProcess: mocks.stopUnexposedOwnedProcess,
}));

vi.mock('node:fs', () => ({
  default: {
    createWriteStream: mocks.log,
    existsSync: () => false,
  },
}));

vi.mock('../tianix/bootstrap', () => ({
  dataRoot: 'C:/owned-data-instance-b',
  pythonPath: 'C:/owned-runtime/python.exe',
  workspaceRoot: 'C:/owned-workspace',
  runtimeRoot: 'C:/owned-runtime',
  sharedCudaDir: 'C:/user/appData/Tianix/shared-cuda',
  resolveSharedCudaDir: (env: NodeJS.ProcessEnv = process.env) =>
    env.PARTICRAFT_SHARED_CUDA_DIR?.trim() || 'C:/user/appData/Tianix/shared-cuda',
  solverStateRoot: 'C:/owned-data-instance-b/solver-mpm-2.0.0',
  solverTokenFile: 'C:/owned-data-instance-b/solver-mpm-2.0.0/service.token',
  preprocessingOnly: false,
  setupPreview: false,
  unifiedSolverLauncher: 'C:/owned-runtime/unified-solver/mpm-solver.exe',
}));

class MockChild extends EventEmitter {
  pid: number;
  exitCode: number | null = null;
  signalCode: NodeJS.Signals | null = null;
  stdin = new PassThrough();
  stdout = new PassThrough();
  stderr = new PassThrough();

  constructor(pid: number) {
    super();
    this.pid = pid;
  }

  kill = vi.fn(() => {
    this.exitCode = 0;
    this.signalCode = 'SIGTERM';
    this.emit('exit', 0, 'SIGTERM');
    return true;
  });
}

function listenOnLoopback(): Promise<{ server: net.Server; port: number }> {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => {
      const addr = server.address();
      if (!addr || typeof addr === 'string') {
        server.close(() => reject(new Error('Failed to bind test loopback server')));
        return;
      }
      resolve({ server, port: addr.port });
    });
  });
}

function closeServer(server: net.Server): Promise<void> {
  return new Promise((resolve) => server.close(() => resolve()));
}

describe('multi-instance first-window port avoidance (HUB-045 regression)', () => {
  const occupiedServers: net.Server[] = [];
  let solverModule: typeof import('../tianix/solverProcess');

  beforeEach(async () => {
    vi.resetModules();
    vi.clearAllMocks();
    mocks.log.mockImplementation(
      () =>
        new Writable({
          write(_data, _encoding, done) {
            done();
          },
        })
    );
    mocks.contain.mockImplementation((target: MockChild) => ({
      ready: Promise.resolve(),
      stop: vi.fn(async () => {
        target.kill();
      }),
    }));
    mocks.stopUnexposedOwnedProcess.mockResolvedValue(undefined);
    solverModule = await import('../tianix/solverProcess');
  });

  afterEach(async () => {
    await solverModule?.stopSolverService().catch(() => {});
    while (occupiedServers.length) {
      await closeServer(occupiedServers.pop()!);
    }
    vi.unstubAllEnvs();
  });

  it('gives the first window Agent and local compute the same avoided free loopback port when default ports are occupied', async () => {
    const occupiedCompute = await listenOnLoopback();
    const occupiedMpm = await listenOnLoopback();
    occupiedServers.push(occupiedCompute.server, occupiedMpm.server);

    const instanceKey = 'instance-b-secret-key-0123456789abcdef';
    vi.stubEnv('SOLVER_API_URL', `http://127.0.0.1:${occupiedCompute.port}`);
    vi.stubEnv('TIANIX_MPM_UPSTREAM', `http://127.0.0.1:${occupiedMpm.port}`);
    vi.stubEnv('SOLVER_API_KEY', instanceKey);
    vi.stubEnv('TIANIX_MPM_UPSTREAM_KEY', 'instance-b-upstream-key');
    vi.stubEnv('TIANIX_SOLVER_URL', undefined);
    vi.stubEnv('VITEST', '');

    let nextPid = 8100;
    const spawned: Array<{ cmd: string; args: string[]; env: Record<string, string | undefined>; child: MockChild }> = [];
    mocks.spawn.mockImplementation((cmd: string, args: string[], opts: { env: Record<string, string | undefined> }) => {
      const child = new MockChild(nextPid++);
      spawned.push({ cmd, args, env: opts.env, child });
      return child;
    });

    // 1. Background solver startup begins (mpm takes time before emitting ready banner).
    const solverStartup = solverModule.startSolverService();

    // 2. First window ensures solver ports are resolved BEFORE spawning independent Agent.
    const resolvedPorts = await solverModule.ensureSolverPortsReady();
    const avoidedComputePort = Number(new URL(resolvedPorts.solverApiUrl).port);
    const avoidedMpmPort = Number(new URL(resolvedPorts.mpmUpstreamUrl).port);

    expect(avoidedComputePort).not.toBe(occupiedCompute.port);
    expect(avoidedMpmPort).not.toBe(occupiedMpm.port);
    expect(avoidedComputePort).not.toBe(avoidedMpmPort);
    expect(avoidedComputePort).toBeGreaterThan(0);
    expect(avoidedMpmPort).toBeGreaterThan(0);

    // 3. First window spawns independent Agent while MPM is still booting.
    const { startIndependentAgent } = await import('./independentAgentProcess');
    const agentPromise = startIndependentAgent('C:/work', 'http://localhost', 'agent-ws-token');
    const agentSpawn = spawned.find((entry) => entry.args.includes('particraft_agent'));
    expect(agentSpawn).toBeDefined();
    expect(agentSpawn!.env.SOLVER_API_URL).toBe(`http://127.0.0.1:${avoidedComputePort}`);
    expect(agentSpawn!.env.SOLVER_API_URL).not.toBe(`http://127.0.0.1:${occupiedCompute.port}`);
    expect(agentSpawn!.env.SOLVER_API_KEY).toBe(instanceKey);
    agentSpawn!.child.stdout.write(JSON.stringify({ port: 19444 }) + '\n');
    await agentPromise;

    // 4. MPM finally becomes ready -> compute gateway spawns on the EXACT same avoided port & key.
    const mpmSpawn = spawned.find((entry) => entry.cmd.endsWith('mpm-solver.exe'));
    expect(mpmSpawn).toBeDefined();
    mpmSpawn!.child.stdout.write(
      JSON.stringify({ event: 'ready', url: `http://127.0.0.1:${avoidedMpmPort}` }) + '\n'
    );
    for (let i = 0; i < 8; i++) await Promise.resolve();

    const computeSpawn = spawned.find((entry) => entry.args.includes('tianix_compute.server'));
    expect(computeSpawn).toBeDefined();
    expect(computeSpawn!.args[computeSpawn!.args.indexOf('--port') + 1]).toBe(
      String(avoidedComputePort)
    );
    expect(computeSpawn!.args[computeSpawn!.args.indexOf('--upstream') + 1]).toBe(
      `http://127.0.0.1:${avoidedMpmPort}`
    );
    expect(computeSpawn!.env.SOLVER_API_KEY).toBe(instanceKey);
    expect(agentSpawn!.env.SOLVER_API_URL).toBe(`http://127.0.0.1:${avoidedComputePort}`);

    computeSpawn!.child.stdout.write(
      JSON.stringify({ service: 'tianix-compute', port: avoidedComputePort }) + '\n'
    );
    await solverStartup;
  });
});
