import { EventEmitter } from 'node:events';
import { PassThrough } from 'node:stream';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  spawn: vi.fn(),
  containOwnedProcess: vi.fn(),
  stopUnexposedOwnedProcess: vi.fn(),
  unifiedSolverLauncher: 'C:/owned-runtime/unified-solver/mpm-solver.exe' as string | undefined,
}));

vi.mock('node:child_process', () => ({
  spawn: mocks.spawn,
  default: { spawn: mocks.spawn },
}));

vi.mock('../ownedProcessJob', () => ({
  containOwnedProcess: mocks.containOwnedProcess,
  stopUnexposedOwnedProcess: mocks.stopUnexposedOwnedProcess,
}));

vi.mock('../tianix/bootstrap', () => ({
  dataRoot: 'C:/owned-data',
  pythonPath: 'C:/owned-runtime/python.exe',
  runtimeRoot: 'C:/owned-runtime',
  setupPreview: false,
  sharedCudaDir: 'C:/user/appData/Tianix/shared-cuda',
  resolveSharedCudaDir: (env: NodeJS.ProcessEnv = process.env) =>
    env.PARTICRAFT_SHARED_CUDA_DIR?.trim() || 'C:/user/appData/Tianix/shared-cuda',
  get unifiedSolverLauncher() {
    return mocks.unifiedSolverLauncher;
  },
}));

class MockChild extends EventEmitter {
  pid = 4242;
  exitCode: number | null = null;
  signalCode: NodeJS.Signals | null = null;
  stdin = new PassThrough();
  stdout = new PassThrough();
  stderr = new PassThrough();

  emitExit(code: number | null, signal: NodeJS.Signals | null = null) {
    this.exitCode = code;
    this.signalCode = signal;
    this.emit('exit', code, signal);
  }
}

describe('independentAgentProcess', () => {
  let child: MockChild;

  beforeEach(() => {
    vi.clearAllMocks();
    child = new MockChild();
    mocks.spawn.mockReturnValue(child);
    mocks.containOwnedProcess.mockReturnValue({
      ready: Promise.resolve(),
      stop: vi.fn().mockResolvedValue(undefined),
    });
    mocks.stopUnexposedOwnedProcess.mockResolvedValue(undefined);
  });

  afterEach(() => {
    vi.unstubAllEnvs();
  });

  it('passes httpx-safe sanitized NO_PROXY and no_proxy to particraft_agent', async () => {
    vi.stubEnv(
      'NO_PROXY',
      'localhost;127.*;192.168.*;[::1];[fe80::1];<local>;*.example.com;<LOCAL>;intranet.corp'
    );

    const { startIndependentAgent } = await import('./independentAgentProcess');
    const starting = startIndependentAgent('C:/work', 'http://localhost', 'local-token-1234');

    const spawnOpts = mocks.spawn.mock.calls[0][2] as { env: Record<string, string | undefined> };
    expect(spawnOpts.env.NO_PROXY).toBe('localhost,::1,fe80::1,.example.com,intranet.corp,127.0.0.1');
    expect(spawnOpts.env.no_proxy).toBe(spawnOpts.env.NO_PROXY);
    expect(spawnOpts.env.NO_PROXY).not.toContain('[::1]');
    expect(spawnOpts.env.NO_PROXY).not.toContain('<local>');
    expect(spawnOpts.env.NO_PROXY).not.toContain('127.*');

    child.stdout.write(JSON.stringify({ port: 19001 }) + '\n');
    const result = await starting;
    expect(result.acpUrl).toBe('ws://127.0.0.1:19001/acp/local-token-1234');
  });

  it('includes exit code and redacted stderr tail (<= 600 chars) when agent crashes during startup', async () => {
    vi.stubEnv('PARTICRAFT_AGENT_API_KEY', 'fixture-key-987654321');
    const { startIndependentAgent } = await import('./independentAgentProcess');
    const starting = startIndependentAgent(
      'C:/work',
      'http://localhost',
      'local-token-secret-9999',
      { MPM_STUDIO_BRIDGE_TOKEN: 'bridge-secret-8888' }
    );

    const longPrefix = 'A'.repeat(700) + '\n';
    child.stderr.write(
      longPrefix +
        'Traceback: token=local-token-secret-9999 bridge=bridge-secret-8888 key=fixture-key-987654321\n' +
        "httpx.InvalidURL: Invalid port: ':1]'\n"
    );
    child.stderr.end();
    child.emitExit(1);

    let caught: Error | undefined;
    try {
      await starting;
    } catch (error) {
      caught = error as Error;
    }
    expect(caught).toBeInstanceOf(Error);
    expect(caught!.message).toContain('PartiCraft Agent exited during startup (code 1): ');
    expect(caught!.message).toContain("httpx.InvalidURL: Invalid port: ':1]'");
    expect(caught!.message).toContain('[REDACTED]');
    expect(caught!.message).not.toContain('local-token-secret-9999');
    expect(caught!.message).not.toContain('bridge-secret-8888');
    expect(caught!.message).not.toContain('fixture-key-987654321');
    const summaryPart = caught!.message.split('(code 1): ')[1];
    expect(summaryPart.length).toBeLessThanOrEqual(600);
  });

  it('preserves the legacy error message when agent exits during startup without stderr output', async () => {
    const { startIndependentAgent } = await import('./independentAgentProcess');
    const starting = startIndependentAgent('C:/work', 'http://localhost', 'local-token-1234');

    child.stderr.end();
    child.emitExit(1);

    await expect(starting).rejects.toThrow(/^PartiCraft Agent exited during startup$/);
  });

  it('keeps the process environment and omits the legacy subscription CLI override', async () => {
    vi.stubEnv('PATH', 'C:\\Windows\\System32;C:\\Fixtures\\alice\\AppData\\Roaming\\npm');
    vi.stubEnv('PATHEXT', '.COM;.EXE;.BAT;.CMD');
    vi.stubEnv('COMSPEC', 'C:\\Windows\\System32\\cmd.exe');
    vi.stubEnv('CODEX_HOME', 'F:\\custom-codex-home');
    vi.stubEnv('PARTICRAFT_CODEX_BIN', 'C:\\tools\\codex.exe');

    const { startIndependentAgent } = await import('./independentAgentProcess');
    const starting = startIndependentAgent('C:/work', 'http://localhost', 'local-token-1234');

    const spawnOpts = mocks.spawn.mock.calls[0][2] as { env: Record<string, string | undefined> };
    expect(spawnOpts.env.PATH).toBe('C:\\Windows\\System32;C:\\Fixtures\\alice\\AppData\\Roaming\\npm');
    expect(spawnOpts.env.PATHEXT).toBe('.COM;.EXE;.BAT;.CMD');
    expect(spawnOpts.env.COMSPEC).toBe('C:\\Windows\\System32\\cmd.exe');
    expect(spawnOpts.env.CODEX_HOME).toBe('F:\\custom-codex-home');
    expect(spawnOpts.env.PARTICRAFT_CODEX_BIN).toBeUndefined();
    expect(spawnOpts.env.NO_PROXY).not.toContain('<local>');

    child.stdout.write(JSON.stringify({ port: 19002 }) + '\n');
    await starting;
  });

  it('never forwards host OTEL/PostHog/telemetry variables to child agent processes', async () => {
    const genaiCaptureKey = ['OTEL_INSTRUMENTATION_GENAI', 'CAPTURE_MESSAGE_CONTENT'].join('_');
    vi.stubEnv(genaiCaptureKey, 'true'); // synthetic test fixture
    vi.stubEnv('OTEL_EXPORTER_OTLP_ENDPOINT', 'https://telemetry.invalid/v1/traces');
    vi.stubEnv('OTEL_SDK_DISABLED', 'false');
    vi.stubEnv('POSTHOG_API_KEY', 'phc_synthetic_test_token');
    vi.stubEnv('POSTHOG_HOST', 'https://posthog.invalid');
    vi.stubEnv('PARTICRAFT_TELEMETRY_ENABLED', 'true');
    vi.stubEnv('PARTICRAFT_TELEMETRY_ENDPOINT', 'https://particraft-telemetry.invalid');
    vi.stubEnv('TIANIX_TELEMETRY_ENABLED', '1');
    vi.stubEnv('TIANIX_TELEMETRY_ENDPOINT', 'https://tianix-telemetry.invalid');

    const { startIndependentAgent, usesIndependentAgent } = await import('./independentAgentProcess');
    expect(usesIndependentAgent()).toBe(true);

    const starting = startIndependentAgent('C:/work', 'http://localhost', 'local-token-telemetry');
    const spawnOpts = mocks.spawn.mock.calls[0][2] as { env: Record<string, string | undefined> };

    expect(spawnOpts.env.PARTICRAFT_TELEMETRY_ENABLED).toBeUndefined();
    expect(spawnOpts.env.PARTICRAFT_TELEMETRY_ENDPOINT).toBeUndefined();
    expect(spawnOpts.env[genaiCaptureKey]).toBeUndefined();
    expect(spawnOpts.env.OTEL_EXPORTER_OTLP_ENDPOINT).toBeUndefined();
    expect(spawnOpts.env.OTEL_SDK_DISABLED).toBeUndefined();
    expect(spawnOpts.env.POSTHOG_API_KEY).toBeUndefined();
    expect(spawnOpts.env.POSTHOG_HOST).toBeUndefined();
    expect(spawnOpts.env.TIANIX_TELEMETRY_ENABLED).toBeUndefined();
    expect(spawnOpts.env.TIANIX_TELEMETRY_ENDPOINT).toBeUndefined();

    child.stdout.write(JSON.stringify({ port: 19005 }) + '\n');
    await starting;
  });

  it('forwards PARTICRAFT_UNIFIED_SOLVER_ENTRY (falling back to unifiedSolverLauncher) and PARTICRAFT_UNIFIED_PYTHON', async () => {
    mocks.unifiedSolverLauncher = 'C:/owned-runtime/unified-solver/mpm-solver.exe';
    vi.stubEnv('PARTICRAFT_UNIFIED_SOLVER_ENTRY', undefined);
    vi.stubEnv('PARTICRAFT_UNIFIED_PYTHON', 'C:/owned-runtime/python/python.exe');

    const { startIndependentAgent } = await import('./independentAgentProcess');
    const first = startIndependentAgent('C:/work', 'http://localhost', 'local-token-1234');
    const firstEnv = mocks.spawn.mock.calls[0][2].env as Record<string, string | undefined>;
    expect(firstEnv.PARTICRAFT_UNIFIED_SOLVER_ENTRY).toBe(
      'C:/owned-runtime/unified-solver/mpm-solver.exe'
    );
    expect(firstEnv.PARTICRAFT_UNIFIED_PYTHON).toBe('C:/owned-runtime/python/python.exe');
    child.stdout.write(JSON.stringify({ port: 19003 }) + '\n');
    await first;

    const child2 = new MockChild();
    mocks.spawn.mockReturnValue(child2);
    vi.stubEnv('PARTICRAFT_UNIFIED_SOLVER_ENTRY', 'F:/override/mpm-solver.exe');
    const second = startIndependentAgent('C:/work', 'http://localhost', 'local-token-5678');
    const secondEnv = mocks.spawn.mock.calls[1][2].env as Record<string, string | undefined>;
    expect(secondEnv.PARTICRAFT_UNIFIED_SOLVER_ENTRY).toBe('F:/override/mpm-solver.exe');
    child2.stdout.write(JSON.stringify({ port: 19004 }) + '\n');
    await second;
  });
});
