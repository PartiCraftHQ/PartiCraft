import { EventEmitter } from 'node:events';
import { describe, expect, it, vi } from 'vitest';
import type { AgentServeResult, Logger } from './agentServe';
import {
  AGENT_SERVE_EXITED_USER_MESSAGE,
  AgentServeLeaseRegistry,
} from './agentServeLeaseRegistry';

function createLogger(): Logger {
  return {
    info: vi.fn(),
    error: vi.fn(),
  };
}

function createAgentServeResult(
  overrides: Partial<
    Pick<AgentServeResult, 'cleanup' | 'hasExited' | 'getExitDetails' | 'process' | 'workingDir'>
  > = {}
): AgentServeResult {
  return {
    acpUrl: 'ws://127.0.0.1:1234/acp?token=test',
    workingDir: '/tmp',
    process: new EventEmitter() as AgentServeResult['process'],
    errorLog: [],
    certFingerprint: null,
    cleanup: vi.fn(async () => undefined),
    hasExited: () => false,
    getExitDetails: () => ({ code: null, signal: null }),
    startupDiagnosticsPath: null,
    getStartupDiagnostics: () => null,
    recordStartupEvent: () => undefined,
    ...overrides,
  };
}

describe('AgentServeLeaseRegistry', () => {
  it('returns the ACP URL for an attached live lease', () => {
    const store = new AgentServeLeaseRegistry(createLogger());
    const lease = store.create(createAgentServeResult(), 'local-secret');

    store.attachWindow(1, lease);

    expect(store.getAcpUrl(1)).toBe('ws://127.0.0.1:1234/acp?token=test');
    expect(store.getSecretKey(1)).toBe('local-secret');
  });

  it('throws a recovery message after the process exits', () => {
    const logger = createLogger();
    const store = new AgentServeLeaseRegistry(logger);
    const result = createAgentServeResult();
    const lease = store.create(result, 'local-secret');
    store.attachWindow(1, lease);

    result.process.emit('exit', 1, null);

    expect(() => store.getAcpUrl(1)).toThrow(AGENT_SERVE_EXITED_USER_MESSAGE);
    expect(() => store.getSecretKey(1)).toThrow(AGENT_SERVE_EXITED_USER_MESSAGE);
    expect(logger.error).toHaveBeenCalledWith(
      'PartiCraft ACP server exited unexpectedly',
      expect.objectContaining({ code: 1, signal: null, windowIds: [1] })
    );
  });

  it('uses the current child exit state when creating the lease', () => {
    const store = new AgentServeLeaseRegistry(createLogger());
    const lease = store.create(
      createAgentServeResult({
        hasExited: () => true,
        getExitDetails: () => ({ code: null, signal: 'SIGTERM' }),
      }),
      'local-secret'
    );

    store.attachWindow(1, lease);

    expect(() => store.getAcpUrl(1)).toThrow(AGENT_SERVE_EXITED_USER_MESSAGE);
  });

  it('cleans up once after the last attached window is released', async () => {
    const cleanup = vi.fn(async () => undefined);
    const store = new AgentServeLeaseRegistry(createLogger());
    const lease = store.create(createAgentServeResult({ cleanup }), 'local-secret');
    store.attachWindow(1, lease);
    store.attachWindow(2, lease);

    await store.releaseWindow(1);
    expect(cleanup).not.toHaveBeenCalled();
    expect(store.getAcpUrl(2)).toBe('ws://127.0.0.1:1234/acp?token=test');
    expect(store.getSecretKey(2)).toBe('local-secret');

    await store.releaseWindow(2);
    expect(cleanup).toHaveBeenCalledTimes(1);
    expect(store.getAcpUrl(2)).toBeNull();
    expect(store.getSecretKey(2)).toBeNull();
  });

  it('creates an external ACP lease without process cleanup', async () => {
    const store = new AgentServeLeaseRegistry(createLogger());
    const lease = store.createExternal('wss://example.com/particraft/acp?token=test', 'external-secret');

    store.attachWindow(1, lease);

    expect(store.getAcpUrl(1)).toBe('wss://example.com/particraft/acp?token=test');
    expect(store.getSecretKey(1)).toBe('external-secret');

    await store.releaseWindow(1);
    expect(store.getAcpUrl(1)).toBeNull();
    expect(store.getSecretKey(1)).toBeNull();
  });

  it('cleans up external leases after the last attached window is released', async () => {
    const cleanup = vi.fn(async () => undefined);
    const store = new AgentServeLeaseRegistry(createLogger());
    const lease = store.createExternal(
      'wss://example.com/particraft/acp?token=test',
      'external-secret',
      cleanup
    );
    store.attachWindow(1, lease);
    store.attachWindow(2, lease);

    await store.releaseWindow(1);
    expect(cleanup).not.toHaveBeenCalled();

    await store.releaseWindow(2);
    expect(cleanup).toHaveBeenCalledTimes(1);
  });

  it('reports only actual owned Agent metadata and never secrets or external URL identities', () => {
    const store = new AgentServeLeaseRegistry(createLogger());
    const process = Object.assign(new EventEmitter(), { pid: 4100 }) as AgentServeResult['process'];
    const owned = store.create(
      createAgentServeResult({ process, workingDir: 'C:/actual project' }),
      'must-not-leak'
    );
    store.attachWindow(1, owned);
    store.attachWindow(2, store.createExternal('ws://127.0.0.1:4100/acp', 'external-secret'));
    const owners = store.taskOwners();
    expect(owners).toEqual([{ pid: 4100, workingDir: 'C:/actual project' }]);
    expect(Object.keys(owners[0]).sort()).toEqual(['pid', 'workingDir']);
    owners[0].pid = 99999;
    const getter = store.taskOwners;
    expect(getter()).toEqual([{ pid: 4100, workingDir: 'C:/actual project' }]);
    expect(getter(2)).toEqual([]);
  });

  it('guards an Agent only when the closing window is its last attached window', async () => {
    const store = new AgentServeLeaseRegistry(createLogger());
    const process = Object.assign(new EventEmitter(), { pid: 4100 }) as AgentServeResult['process'];
    const lease = store.create(createAgentServeResult({ process }), 'secret');
    store.attachWindow(1, lease);
    store.attachWindow(2, lease);
    expect(store.taskOwners()).toEqual([{ pid: 4100, workingDir: '/tmp' }]);
    expect(store.taskOwners(1)).toEqual([]);
    expect(store.taskOwners(2)).toEqual([]);
    expect(store.continuationOwner(1)?.pid).toBe(4100);
    expect(store.continuationOwner(2)?.pid).toBe(4100);
    await store.releaseWindow(1);
    expect(store.taskOwners(2)).toEqual([{ pid: 4100, workingDir: '/tmp' }]);
    expect(store.taskOwners(1)).toEqual([]);
    await store.releaseWindow(2);
    expect(store.taskOwners()).toEqual([]);
  });

  it('deduplicates owned live PIDs across leases and excludes exited or cleaning leases', async () => {
    const store = new AgentServeLeaseRegistry(createLogger());
    const process = Object.assign(new EventEmitter(), { pid: 4100 }) as AgentServeResult['process'];
    const first = store.create(createAgentServeResult({ process }), 'one');
    const second = store.create(createAgentServeResult({ process }), 'two');
    store.attachWindow(1, first);
    store.attachWindow(2, second);
    expect(store.taskOwners()).toHaveLength(1);
    await store.cleanupLease(first);
    expect(store.taskOwners()).toHaveLength(1);
    process.emit('exit', 1, null);
    expect(store.taskOwners()).toEqual([]);
  });

  it('reads current process exit state even before the exit listener has dispatched', () => {
    let exited = false;
    const store = new AgentServeLeaseRegistry(createLogger());
    const process = Object.assign(new EventEmitter(), { pid: 4100 }) as AgentServeResult['process'];
    store.attachWindow(
      1,
      store.create(createAgentServeResult({ process, hasExited: () => exited }), 'secret')
    );
    expect(store.taskOwners()).toHaveLength(1);
    exited = true;
    expect(store.taskOwners()).toEqual([]);
  });

  it.each([undefined, 0, -1, 1.5, Number.NaN])(
    'does not invent ownership for invalid child PID %s',
    (pid) => {
      const store = new AgentServeLeaseRegistry(createLogger());
      const process = Object.assign(new EventEmitter(), { pid }) as AgentServeResult['process'];
      store.attachWindow(1, store.create(createAgentServeResult({ process }), 'secret'));
      expect(store.taskOwners()).toEqual([]);
    }
  );
});

describe('confirmed Agent cleanup failures', () => {
  it('retains an attached lease and its owner when cleanup fails, then permits a confirmed retry', async () => {
    const error = new Error('owned child did not exit');
    const cleanup = vi.fn(async () => {}).mockRejectedValueOnce(error);
    const process = Object.assign(new EventEmitter(), { pid: 4100 }) as AgentServeResult['process'];
    const store = new AgentServeLeaseRegistry(createLogger());
    const lease = store.create(createAgentServeResult({ process, cleanup }), 'secret');
    store.attachWindow(1, lease);
    await expect(store.cleanupAll()).rejects.toBe(error);
    expect(store.activeLeaseCount()).toBe(1);
    expect(store.get(1)).toBe(lease);
    expect(lease.cleanedUp).toBe(false);
    expect(store.taskOwners()).toEqual([{ pid: 4100, workingDir: '/tmp' }]);
    await expect(store.cleanupAll()).resolves.toBeUndefined();
    expect(cleanup).toHaveBeenCalledTimes(2);
    expect(store.activeLeaseCount()).toBe(0);
    expect(store.get(1)).toBeNull();
  });

  it('retains a failed last-window cleanup even after its visible window has gone', async () => {
    const error = new Error('owned child shutdown failed');
    const cleanup = vi.fn(async () => {}).mockRejectedValueOnce(error);
    const store = new AgentServeLeaseRegistry(createLogger());
    const lease = store.create(createAgentServeResult({ cleanup }), 'secret');
    store.attachWindow(1, lease);
    await expect(store.releaseWindow(1)).rejects.toBe(error);
    expect(store.activeLeaseCount()).toBe(1);
    expect(lease.cleanedUp).toBe(false);
    await store.cleanupAll();
    expect(store.activeLeaseCount()).toBe(0);
    expect(cleanup).toHaveBeenCalledTimes(2);
  });
});
