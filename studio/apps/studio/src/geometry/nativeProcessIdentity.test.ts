import { EventEmitter } from 'node:events';
import { PassThrough } from 'node:stream';
import { beforeEach, afterEach, expect, it, vi } from 'vitest';

const mock = vi.hoisted(() => ({ spawn: vi.fn() }));
vi.mock('node:child_process', () => ({ spawn: mock.spawn, default: { spawn: mock.spawn } }));
vi.mock('../tianix/bootstrap', () => ({
  pythonPath: 'runtime/python.exe',
  runtimeRoot: 'runtime',
}));
import {
  nativeEngineIdentityStatus,
  verifyNativeEngineIdentity,
  closeNativeEngineObservers,
} from './nativeProcessIdentity';

const receipt = {
  provider: 'native',
  pid: 42,
  runtime_id: 'physical',
  process_identity: { executable: 'PartiCraft.exe', created_token: 'precise-token' },
};
let children: (EventEmitter & { stdin: PassThrough; stdout: PassThrough; stderr: PassThrough })[];
beforeEach(() => {
  vi.useFakeTimers();
  children = [];
  mock.spawn.mockReset().mockImplementation(() => {
    const child = Object.assign(new EventEmitter(), {
      stdin: new PassThrough(),
      stdout: new PassThrough(),
      stderr: new PassThrough(),
    });
    children.push(child);
    return child;
  });
});
afterEach(() => {
  closeNativeEngineObservers();
  vi.useRealTimers();
});

it('does not trust a saved ready PID before OS executable/incarnation verification', async () => {
  expect(nativeEngineIdentityStatus(receipt)).toBe('pending');
  const ready = verifyNativeEngineIdentity(receipt);
  children[0].stdout.write('{"status":"stopped"}\n');
  expect(await ready).toBe('stopped');
  expect(nativeEngineIdentityStatus(receipt)).toBe('stopped');
  expect(mock.spawn).toHaveBeenCalledTimes(1);
  expect(mock.spawn.mock.calls[0][1]).toContain('--watch-engine');
});

it('shares one process-lifetime observer across contexts and idle reads', async () => {
  const ready = verifyNativeEngineIdentity(receipt);
  children[0].stdout.write('{"status":"verified"}\n');
  expect(await ready).toBe('verified');
  for (let index = 0; index < 50; index++)
    expect(nativeEngineIdentityStatus({ ...receipt, active_directory: `context-${index}` })).toBe(
      'verified'
    );
  expect(mock.spawn).toHaveBeenCalledTimes(1);
  children[0].emit('exit', 0);
  expect(nativeEngineIdentityStatus(receipt)).toBe('stopped');
  // A recycled PID cannot revive the process handle bound by the observer.
  children[0].emit('exit', 0);
  expect(nativeEngineIdentityStatus(receipt)).toBe('stopped');
});

it('a new creation token on the same PID is verified separately', async () => {
  verifyNativeEngineIdentity(receipt);
  children[0].stdout.write('{"status":"verified"}\n');
  expect(
    nativeEngineIdentityStatus({
      ...receipt,
      process_identity: { ...receipt.process_identity, created_token: 'later-process' },
    })
  ).toBe('pending');
  expect(mock.spawn).toHaveBeenCalledTimes(2);
  children[1].stdout.write('{"status":"stopped"}\n');
});

it('observer errors and timeouts do not claim a healthy native window', async () => {
  const ready = verifyNativeEngineIdentity(receipt);
  await vi.advanceTimersByTimeAsync(5001);
  expect(await ready).toBe('unknown');
  expect(children[0].stdin.writableEnded).toBe(true);
});

it('desktop disposal closes only its observer input pipe and sends no native process signal', () => {
  nativeEngineIdentityStatus(receipt);
  children[0].stdout.write('{"status":"verified"}\n');
  closeNativeEngineObservers();
  expect(children[0].stdin.writableEnded).toBe(true);
});
