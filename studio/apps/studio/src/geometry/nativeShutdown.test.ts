import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { PassThrough } from 'node:stream';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const mock = vi.hoisted(() => ({
  calls: [] as any[],
  result: '{"ok":true,"stopped":true,"save_completed":true}',
  error: null as Error | null,
}));
vi.mock('node:child_process', () => {
  const execFile = vi.fn((file, args, options, callback) => {
    const input = new PassThrough();
    let request = '';
    input.on('data', (chunk) => {
      request += chunk;
    });
    input.on('finish', () => {
      mock.calls.push({ file, args, options, request: JSON.parse(request) });
      callback(mock.error, mock.result, '');
    });
    return { stdin: input };
  });
  return { execFile, default: { execFile } };
});
vi.mock('../tianix/bootstrap', () => ({
  pythonPath: 'owned/python.exe',
  runtimeRoot: 'owned/runtime',
}));
import { nativeConversationRoots, shutdownNativeEngine } from './nativeShutdown';
const temporary: string[] = [];
beforeEach(() => {
  mock.calls.length = 0;
  mock.error = null;
  mock.result = '{"ok":true,"stopped":true,"save_completed":true}';
});
afterEach(() => {
  for (const directory of temporary.splice(0))
    fs.rmSync(directory, { recursive: true, force: true });
});
const target = {
  directory: 'trusted/conversation',
  engine: {
    provider: 'native',
    pid: 123,
    runtime_id: 'actual',
    process_identity: { created_token: '111' },
  },
};

it('binds a no-save stop to the exact native identity and bounded CLI budget', async () => {
  await shutdownNativeEngine(target, false);
  const call = mock.calls[0];
  expect(call.request).toEqual({
    directory: target.directory,
    method: 'shutdown',
    args: {
      provider: 'native',
      expected_engine: target.engine,
      save: false,
      grace_seconds: 3,
      force_after_timeout: true,
    },
  });
  expect(call.options.timeout).toBe(10000);
  expect(call.options.windowsHide).toBe(true);
});

it('allows a longer save wait while never authorizing a force stop', async () => {
  await shutdownNativeEngine(target, true);
  expect(mock.calls[0].request.args).toMatchObject({
    save: true,
    grace_seconds: 15,
    force_after_timeout: false,
  });
  expect(mock.calls[0].options.timeout).toBe(22000);
});

it.each([
  '{"ok":true,"stopped":false}',
  '{"ok":true,"stopped":true,"save_completed":false}',
  'invalid JSON',
])('refuses an unconfirmed save receipt: %s', async (receipt) => {
  mock.result = receipt;
  await expect(shutdownNativeEngine(target, true)).rejects.toThrow();
});

it('does not interpret a subprocess timeout as a confirmed native exit', async () => {
  mock.error = new Error('timeout');
  await expect(shutdownNativeEngine(target, false)).rejects.toThrow('退出尚未确认');
});

it('discovers only one level of real conversations; a bare project is not a native work context', () => {
  const project = fs.mkdtempSync(path.join(os.tmpdir(), 'particraft-quit-context-'));
  temporary.push(project);
  const context = path.join(project, 'conversations/actual');
  const nested = path.join(context, 'conversations/not-project-context');
  fs.mkdirSync(nested, { recursive: true });
  fs.writeFileSync(path.join(context, 'conversation.json'), '{}');
  fs.writeFileSync(path.join(nested, 'conversation.json'), '{}');
  fs.mkdirSync(path.join(project, 'conversations/empty'));
  expect(nativeConversationRoots([project])).toEqual([context]);
  expect(nativeConversationRoots([context])).toEqual([context, nested]);
});
