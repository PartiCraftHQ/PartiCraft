import { EventEmitter } from 'node:events';
import path from 'node:path';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mock = vi.hoisted(() => ({ execFile: vi.fn() }));
vi.mock('node:child_process', () => ({
  execFile: mock.execFile,
  default: { execFile: mock.execFile },
}));
vi.mock('./bootstrap', () => ({ pythonPath: 'C:/bundled runtime/python.exe' }));
import { LocalTaskHost, type LocalTaskRef } from './localTaskHost';

const task: LocalTaskRef = {
  root: 'C:/project/conversation',
  task_id: 'python-abc',
  title: '真实山地粒子',
  status: 'running',
};

describe('local task host process adapter', () => {
  let payloads: Record<string, unknown>[];
  let callbacks: Array<(error: Error | null, stdout: string, stderr: string) => void>;
  let stdin: EventEmitter & { end: ReturnType<typeof vi.fn> };
  beforeEach(() => {
    vi.clearAllMocks();
    payloads = [];
    callbacks = [];
    stdin = Object.assign(new EventEmitter(), {
      end: vi.fn((raw: string) => payloads.push(JSON.parse(raw))),
    });
    mock.execFile.mockImplementation(
      (
        _exe: unknown,
        _args: unknown,
        _options: unknown,
        callback: (error: Error | null, stdout: string, stderr: string) => void
      ) => {
        callbacks.push(callback);
        return { stdin };
      }
    );
  });

  it('does not launch any interpreter or query roots when no Agent owner will be stopped', async () => {
    const roots = vi.fn(() => ['C:/project']);
    const host = new LocalTaskHost(() => [], roots);
    expect(await host.list(12)).toEqual([]);
    expect(await host.list()).toEqual([]);
    expect(roots).not.toHaveBeenCalled();
    expect(mock.execFile).not.toHaveBeenCalled();
  });

  it('passes only owned PIDs and authorized roots through stdin without a shell', async () => {
    const owners = vi.fn(() => [
      { pid: 713, workingDir: 'C:/project' },
      { pid: 713, workingDir: 'C:/project' },
    ]);
    const host = new LocalTaskHost(owners, () => ['C:/project', 'C:/registered project']);
    const listing = host.list(42);
    expect(owners).toHaveBeenCalledWith(42);
    expect(mock.execFile).toHaveBeenCalledWith(
      'C:/bundled runtime/python.exe',
      ['-I', '-X', 'utf8', '-m', 'tianix_solver_mcp.project_python', '--host-tasks'],
      expect.objectContaining({
        windowsHide: true,
        timeout: 15000,
        maxBuffer: 4194304,
        encoding: 'utf-8',
      }),
      expect.any(Function)
    );
    expect(mock.execFile.mock.calls[0][2].shell).toBeUndefined();
    expect(payloads).toEqual([
      {
        action: 'list',
        owners: [713],
        roots: [path.resolve('C:/project'), path.resolve('C:/registered project')],
      },
    ]);
    callbacks[0](null, JSON.stringify({ tasks: [task] }), '');
    expect(await listing).toEqual([task]);
  });

  it('keeps an unknown local state visible rather than treating it as completed', async () => {
    const host = new LocalTaskHost(
      () => [{ pid: 9, workingDir: 'C:/project' }],
      () => []
    );
    const listing = host.list();
    callbacks[0](null, JSON.stringify({ tasks: [{ ...task, status: 'unknown' }] }), '');
    expect((await listing)[0].status).toBe('unknown');
  });

  it('sends cancellation refs to the token-aware helper and does not kill arbitrary PIDs', async () => {
    const owners = vi.fn(() => [{ pid: 9, workingDir: 'C:/project' }]);
    const host = new LocalTaskHost(owners, () => []);
    const cancelling = host.cancel([task]);
    expect(payloads[0]).toEqual({
      action: 'cancel',
      owners: [9],
      roots: [path.resolve('C:/project')],
      tasks: [task],
    });
    // A successful cancellation request is not a claim that the worker has
    // exited; JobHost continues querying the still-running ref.
    callbacks[0](null, JSON.stringify({ tasks: [task] }), '');
    await cancelling;
    expect(mock.execFile.mock.calls[0][1]).not.toContain('taskkill');
  });

  it('skips an empty cancellation request', async () => {
    const host = new LocalTaskHost(
      () => [{ pid: 9, workingDir: 'C:/project' }],
      () => []
    );
    await host.cancel([]);
    expect(mock.execFile).not.toHaveBeenCalled();
  });

  it.each([
    '{}',
    '{invalid',
    '{"tasks":[{"root":"x"}]}',
    '{"tasks":null}',
    '{"tasks":[],"ok":false,"error":"not owned"}',
  ])('rejects incomplete or failed helper receipts: %s', async (response) => {
    const host = new LocalTaskHost(
      () => [{ pid: 9, workingDir: 'C:/project' }],
      () => []
    );
    const listing = host.list();
    const rejected = expect(listing).rejects.toThrow('无法确认');
    callbacks[0](null, response, '');
    await rejected;
  });

  it('retains helper failure diagnostics and leaves process termination to the owner guard', async () => {
    const host = new LocalTaskHost(
      () => [{ pid: 9, workingDir: 'C:/project' }],
      () => []
    );
    const listing = host.list();
    const rejected = expect(listing).rejects.toMatchObject({
      cause: expect.objectContaining({ message: 'exact process identity unavailable' }),
    });
    stdin.emit('error', new Error('EPIPE'));
    callbacks[0](new Error('CLI exited'), '', 'exact process identity unavailable');
    await rejected;
    expect(mock.execFile).toHaveBeenCalledTimes(1);
  });

  it('rejects cancellation of uncertain tasks instead of pretending it succeeded', async () => {
    const host = new LocalTaskHost(
      () => [{ pid: 9, workingDir: 'C:/project' }],
      () => []
    );
    const cancelling = host.cancel([{ ...task, status: 'unknown' }]);
    const rejected = expect(cancelling).rejects.toThrow('无法核对');
    callbacks[0](new Error('cancel rejected'), '', 'queued task ownership is unknown');
    await rejected;
  });
});
