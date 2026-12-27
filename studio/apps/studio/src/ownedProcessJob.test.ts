import { EventEmitter } from 'node:events';
import { PassThrough } from 'node:stream';
import type { ChildProcess } from 'node:child_process';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
const mock = vi.hoisted(() => ({ spawn: vi.fn() }));
vi.mock('node:child_process', () => ({ spawn: mock.spawn, default: { spawn: mock.spawn } }));
import { containOwnedProcess, stopUnexposedOwnedProcess } from './ownedProcessJob';

let guard: EventEmitter & { stdin: PassThrough; stdout: PassThrough; stderr: PassThrough };
let input = '';
beforeEach(() => {
  input = '';
  guard = Object.assign(new EventEmitter(), {
    stdin: new PassThrough(),
    stdout: new PassThrough(),
    stderr: new PassThrough(),
  });
  guard.stdin.on('data', (chunk) => {
    input += chunk;
  });
  mock.spawn.mockReset().mockReturnValue(guard);
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllEnvs();
});
const create = () =>
  containOwnedProcess({ pid: 123 } as ChildProcess, {
    executable: 'trusted/agent.exe',
    pythonPath: 'trusted/python.exe',
    runtimeRoot: 'trusted',
    notBefore: Date.now() / 1000,
  });

it('establishes exact spawn authority without passing Agent API credentials to the guard', async () => {
  vi.stubEnv('OPENAI_API_KEY', 'unit-test-secret-never-forward');
  const owned = create();
  const request = JSON.parse(input.trim());
  expect(request.pid).toBe(123);
  expect(request.parent_pid).toBe(process.pid);
  expect(request.executable).toBe('trusted/agent.exe');
  expect(mock.spawn.mock.calls[0][2].env).not.toHaveProperty('OPENAI_API_KEY');
  expect(mock.spawn.mock.calls[0][2].windowsHide).toBe(true);
  guard.stdout.write('{"ready":true}\n');
  await owned.ready;
});

it('waits for confirmed whole-job exit and coalesces duplicate cleanup calls', async () => {
  const owned = create();
  guard.stdout.write('{"ready":true}\n');
  await owned.ready;
  const first = owned.stop();
  expect(owned.stop()).toBe(first);
  let resolved = false;
  void first.then(() => {
    resolved = true;
  });
  await Promise.resolve();
  expect(resolved).toBe(false);
  expect(input).toContain('{"stop":true}');
  guard.stdout.write('{"ok":true,"stopped":true}\n');
  await first;
  expect(resolved).toBe(true);
});

it('refuses an Agent guard that exited before confirming ownership', async () => {
  const owned = create();
  guard.emit('exit', 1);
  await expect(owned.ready).rejects.toThrow('尚未确认');
  await expect(owned.stop()).rejects.toThrow();
});

it('does not report child-tree cleanup success on guard death', async () => {
  const owned = create();
  guard.stdout.write('{"ready":true}\n');
  await owned.ready;
  const stopping = owned.stop();
  await Promise.resolve();
  guard.emit('exit', 1);
  await expect(stopping).rejects.toThrow('尚未确认');
});

it('ends startup containment after a finite wait', async () => {
  vi.useFakeTimers();
  const owned = create();
  const refused = expect(owned.ready).rejects.toThrow('核验超时');
  await vi.advanceTimersByTimeAsync(45000);
  await refused;
  expect(guard.stdin.writableEnded).toBe(true);
});

it('does not treat a pending guard stop as success after its deadline', async () => {
  vi.useFakeTimers();
  const owned = create();
  guard.stdout.write('{"ready":true}\n');
  await owned.ready;
  const refused = expect(owned.stop()).rejects.toThrow('退出未确认');
  await vi.advanceTimersByTimeAsync(7000);
  await refused;
});

it('accepts a confirmed late stopped receipt on retry after the deadline', async () => {
  vi.useFakeTimers();
  const owned = create();
  guard.stdout.write('{"ready":true}\n');
  await owned.ready;
  const first = owned.stop();
  const refused = expect(first).rejects.toThrow('退出未确认');
  await vi.advanceTimersByTimeAsync(7000);
  await refused;
  expect(owned.stop()).toBe(first);
  guard.stdout.write('{"ok":true,"stopped":true}\n');
  await expect(owned.stop()).resolves.toBeUndefined();
});

const unexposedChild = () =>
  Object.assign(new EventEmitter(), {
    exitCode: null,
    signalCode: null,
    killed: false,
    kill: vi.fn().mockReturnValue(true),
  });

it('waits for actual startup-child exit even after the kill signal was sent', async () => {
  const child = unexposedChild();
  const stopped = stopUnexposedOwnedProcess(child as unknown as ChildProcess, () => false);
  let complete = false;
  void stopped.then(() => {
    complete = true;
  });
  await Promise.resolve();
  expect(child.kill).toHaveBeenCalledWith('SIGKILL');
  expect(complete).toBe(false);
  child.emit('exit', 0);
  await stopped;
  expect(complete).toBe(true);
});

it('bounds startup-child cleanup when no real exit is confirmed', async () => {
  vi.useFakeTimers();
  const child = unexposedChild();
  child.killed = true;
  const stopped = stopUnexposedOwnedProcess(child as unknown as ChildProcess, () => false);
  const refused = expect(stopped).rejects.toThrow('停止尚未确认');
  await vi.advanceTimersByTimeAsync(3000);
  await refused;
  expect(child.listenerCount('exit')).toBe(0);
});

it('does not signal an already exited startup child', async () => {
  const child = unexposedChild();
  await stopUnexposedOwnedProcess(child as unknown as ChildProcess, () => true);
  expect(child.kill).not.toHaveBeenCalled();
});
