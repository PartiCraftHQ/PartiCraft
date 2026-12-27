import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createHash } from 'node:crypto';
import { execFile, spawn } from 'node:child_process';
import type { BrowserWindow, IpcMainInvokeEvent } from 'electron';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

// These tests exercise the desktop/native acknowledgement boundary. Their
// simulated native receipts do not substitute for real HWND/display acceptance.
const mock = vi.hoisted(() => ({
  handlers: new Map<string, (...args: any[]) => any>(),
  events: new Map<string, (...args: any[]) => void>(),
  runtimeRoot: 'fixture/runtime',
  dataRoot: undefined as string | undefined,
  identityStatus: vi.fn(() => 'verified'),
  shutdown: vi.fn<(...args: any[]) => Promise<void>>(async () => {}),
  control: vi.fn(),
}));
vi.mock('./resourceHealth', () => ({
  readResourceHealth: vi.fn(async () => ({
    memory: { total_bytes: 16 * 1024 ** 3 },
    disk: { total_bytes: 64 * 1024 ** 3 },
    gpu: null,
  })),
}));
vi.mock('./projectTaskControl', () => ({ requestProjectControl: mock.control }));
vi.mock('./nativeShutdown', () => ({ shutdownNativeEngine: mock.shutdown }));
vi.mock('./nativeProcessIdentity', () => ({
  nativeEngineIdentityStatus: mock.identityStatus,
  verifyNativeEngineIdentity: vi.fn(async () => mock.identityStatus()),
  closeNativeEngineObservers: vi.fn(),
}));
vi.mock('electron', () => ({
  ipcMain: {
    handle: (name: string, handler: (...args: any[]) => any) => mock.handlers.set(name, handler),
  },
  app: { on: (name: string, handler: (...args: any[]) => void) => mock.events.set(name, handler) },
}));
vi.mock('node:child_process', () => {
  const execFile = vi.fn(() => {
    throw new Error('Idle state reads must not spawn a Python process.');
  });
  const spawn = vi.fn(() => {
    throw new Error('State and host requests must not start a process.');
  });
  return { execFile, spawn, default: { execFile, spawn } };
});
vi.mock('../tianix/bootstrap', () => ({
  pythonPath: 'fixture/python.exe',
  get runtimeRoot() {
    return mock.runtimeRoot;
  },
  get dataRoot() {
    return mock.dataRoot ?? path.resolve(mock.runtimeRoot, '../data');
  },
}));
import { registerNativeGeometryHost } from './nativeGeometryHost';

const roots: string[] = [];
const bounds = { x: 400, y: 60, width: 500, height: 420 };
const appearance = {
  theme: 'dark',
  background: '#22252A',
  surface: '#3F434B',
  text: '#FFFFFF',
  muted: '#878787',
  border: '#3F434B',
  accent: '#7CACFF',
};
const taskId = 'cad-' + 'a'.repeat(32);

function write(filename: string, value: unknown) {
  fs.mkdirSync(path.dirname(filename), { recursive: true });
  fs.writeFileSync(filename, JSON.stringify(value));
}
function read(filename: string) {
  return JSON.parse(fs.readFileSync(filename, 'utf8'));
}
function base(root: string, provider = 'native') {
  const name = provider.replace(/[^a-zA-Z0-9_-]/g, '_').slice(0, 60);
  const digest = createHash('sha256').update(provider).digest('hex').slice(0, 8);
  return path.join(root, '.particraft/geometry/providers', `${name}-${digest}`);
}
function root(provider = 'native') {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'particraft-native-host-'));
  roots.push(directory);
  write(path.join(directory, '.particraft/geometry/current.json'), { provider });
  return directory;
}
function engine(directory: string, provider = 'native') {
  write(path.join(base(directory, provider), 'engine.json'), {
    provider,
    pid: 4242,
    status: 'ready',
    native_window: '2000',
    host_window: '3000',
    hosting_mode: 'native-container',
  });
}
function sharedEngine(directories: string[]) {
  mock.runtimeRoot = path.join(directories[0], '.local/runtime');
  const runtime_base = path.resolve(
    mock.runtimeRoot,
    '../data/native-geometry/native-0123456789abcdef'
  );
  const physical = {
    provider: 'native',
    pid: 4242,
    status: 'ready',
    native_window: '2000',
    host_window: '3000',
    hosting_mode: 'native-container',
    runtime_id: 'runtime-1',
    runtime_base,
    active_directory: directories[0],
    context_generation: 1,
  };
  for (const directory of directories) write(path.join(base(directory), 'engine.json'), physical);
  write(path.join(runtime_base, 'engine.json'), physical);
  return physical;
}
function ack(directory: string, overrides: Record<string, unknown> = {}, provider = 'native') {
  const request = read(path.join(base(directory, provider), 'host.json'));
  const engineFile = path.join(base(directory, provider), 'engine.json');
  let physical = fs.existsSync(engineFile) ? read(engineFile) : {};
  if (physical.runtime_base && fs.existsSync(path.join(physical.runtime_base, 'engine.json'))) {
    const shared = read(path.join(physical.runtime_base, 'engine.json'));
    if (shared.runtime_id === physical.runtime_id && shared.provider === physical.provider) {
      physical = {
        ...shared,
        active_directory: directory,
        context_generation:
          shared.context_generation + (shared.active_directory === directory ? 0 : 1),
      };
      write(path.join(physical.runtime_base, 'engine.json'), physical);
    }
  }
  write(path.join(base(directory, provider), 'host-ack.json'), {
    request_id: request.request_id,
    visible: request.visible,
    hosted: request.visible,
    parent: request.parent,
    hosting_mode: 'native-container',
    native_window: '2000',
    host_window: '3000',
    native_parent: '3000',
    host_parent: request.parent,
    ...(physical.runtime_id
      ? {
          runtime_id: physical.runtime_id,
          active_directory: directory,
          context_generation: physical.context_generation,
        }
      : {}),
    bounds: { x: request.x, y: request.y, width: request.width, height: request.height },
    ...overrides,
  });
}
function setup(
  ensureSolver?: () => Promise<void>,
  shutdownOptions?: Parameters<typeof registerNativeGeometryHost>[3]
) {
  const windows = [1, 2].map((id) => {
    const callbacks = new Map<string, (...args: any[]) => void>();
    const handle = Buffer.alloc(8);
    handle.writeBigUInt64LE(BigInt(1000 + id));
    return {
      id,
      callbacks,
      on: (name: string, handler: (...args: any[]) => void) => callbacks.set(name, handler),
      getNativeWindowHandle: () => handle,
      isFocused: vi.fn(() => true),
    };
  });
  const events = windows.map((window) => ({
    windowId: window.id,
    sender: { getZoomFactor: vi.fn(() => 1) },
  }));
  const authorize = vi.fn((event: any) => {
    const window = windows.find((candidate) => candidate.id === event?.windowId);
    if (!window) throw new Error('Untrusted renderer');
    return window as unknown as BrowserWindow;
  });
  const lifecycle = registerNativeGeometryHost(
    (directory) => roots.includes(directory),
    authorize,
    ensureSolver,
    shutdownOptions
  );
  for (const window of windows) mock.events.get('browser-window-created')?.({}, window);
  const invoke = (name: string, directory: string, args?: unknown, event = events[0]) =>
    mock.handlers.get(`geometry:${name}`)!(event as unknown as IpcMainInvokeEvent, directory, args);
  return { windows, events, authorize, invoke, lifecycle };
}

it('starts a retired pending view and forwards the exact restore without replaying source', async () => {
  const directory = root();
  write(path.join(base(directory), 'engine.json'), {
    provider: 'native',
    pid: 0,
    status: 'stopped',
  });
  write(path.join(base(directory), 'pending-publication.json'), {
    schema: 'particraft-deferred-native-publication/v1',
    state: 'pending',
    directory,
    id: 'saved-after-quit',
  });
  const { events } = setup();
  const { callbacks, inputs } = stubOpen();
  const opening = mock.handlers.get('geometry:open')!(events[0], directory, 'native', {
    restoreDeferred: 'saved-after-quit',
  });
  expect(JSON.parse(inputs[0].toString('utf8'))).toMatchObject({ method: 'start' });
  callbacks[0](null, JSON.stringify({ provider: 'native', pid: 5151, status: 'starting' }), '');
  expect(await opening).toMatchObject({ ok: true, engine: { publication_pending: true } });
  expect(read(path.join(base(directory), 'control.json'))).toMatchObject({
    reload: true,
    restore_deferred: 'saved-after-quit',
  });
  expect(spawn).not.toHaveBeenCalled();
});

it('restores an exact pending publication without spawning or replaying its old task', async () => {
  const directory = root();
  const physical = sharedEngine([directory]);
  write(path.join(base(directory), 'pending-publication.json'), {
    schema: 'particraft-deferred-native-publication/v1',
    state: 'pending',
    directory,
    id: 'committed-version',
  });
  const { events, invoke } = setup();
  const result = await mock.handlers.get('geometry:open')!(events[0], directory, 'native', {
    restoreDeferred: 'committed-version',
  });
  expect(result).toMatchObject({ ok: true, engine: { publication_pending: true } });
  const control = read(path.join(physical.runtime_base, 'control.json'));
  expect(control).toMatchObject({ directory, reload: true, restore_deferred: 'committed-version' });
  const hiding = invoke('host', directory, null);
  ack(directory, {
    visible: false,
    hosted: false,
    reason: { code: 'publication_pending', message: 'Saved model is waiting for explicit restore' },
  });
  await vi.advanceTimersByTimeAsync(50);
  await hiding;
  expect(read(path.join(physical.runtime_base, 'control.json'))).toEqual(control);
  expect(execFile).not.toHaveBeenCalled();
  expect(spawn).not.toHaveBeenCalled();
  const rejected = await mock.handlers.get('geometry:open')!(events[0], directory, 'native', {
    restoreDeferred: 'old-version',
  });
  expect(rejected).toMatchObject({ ok: false });
  expect(await invoke('selectReferences', directory, ['old-face'])).toMatchObject({ ok: false });
  expect(read(path.join(physical.runtime_base, 'control.json'))).toEqual(control);
});

beforeEach(() => {
  mock.handlers.clear();
  mock.events.clear();
  mock.runtimeRoot = 'fixture/runtime';
  mock.dataRoot = undefined;
  mock.identityStatus.mockReset().mockReturnValue('verified');
  mock.shutdown.mockReset().mockResolvedValue(undefined);
  mock.control.mockReset().mockResolvedValue({ ok: true });
  vi.useFakeTimers();
  vi.spyOn(process, 'kill').mockReturnValue(true);
  vi.mocked(execFile).mockClear();
  vi.mocked(execFile).mockImplementation(() => {
    throw new Error('Unexpected native startup');
  });
});
afterEach(() => {
  vi.clearAllTimers();
  vi.useRealTimers();
  vi.restoreAllMocks();
  for (const directory of roots.splice(0)) {
    const resolved = path.resolve(directory);
    if (
      !resolved.startsWith(path.resolve(os.tmpdir()) + path.sep) ||
      !path.basename(resolved).startsWith('particraft-native-host-')
    )
      throw new Error('Unexpected test cleanup target');
    fs.rmSync(resolved, { recursive: true, force: true });
  }
});

it('supplies bound task facts without loading geometry or starting any process', async () => {
  const directory = root();
  write(path.join(directory, '.particraft/geometry/current.json'), {
    provider: 'native',
    task_id: taskId,
  });
  const file = path.join(base(directory), 'tasks', taskId + '.json');
  write(file, {
    task_id: taskId,
    status: 'cancelled',
    execution: { script_started_at: 100 },
    worker_progress: { code: '校验结果' },
    cancellation: { phase: 'before_commit', model_committed: false },
    checkpoints: [{ documents: ['PRIVATE_GEOMETRY'] }],
    traceback: 'PRIVATE_ERROR',
  });
  const original = fs.readFileSync(file, 'utf8');
  const ensureSolver = vi.fn();
  const { invoke } = setup(ensureSolver);
  await expect(invoke('taskFacts', directory, {}, { windowId: 999 } as never)).rejects.toThrow(
    'Untrusted renderer'
  );
  await expect(invoke('taskFacts', path.join(directory, 'untrusted'))).rejects.toThrow();
  const facts = await invoke('taskFacts', directory);
  expect(facts).toMatchObject({
    taskId,
    state: 'cancelled',
    scriptHasStarted: true,
    lastWorkerPhase: '校验结果',
    modelCommitted: false,
  });
  expect(JSON.stringify(facts)).not.toContain('PRIVATE');
  expect(fs.readFileSync(file, 'utf8')).toBe(original);
  expect(ensureSolver).not.toHaveBeenCalled();
  expect(execFile).not.toHaveBeenCalled();
  expect(spawn).not.toHaveBeenCalled();
});

it.each(['cancelTasks', 'resources'])(
  'authorizes %s without starting a solver or CAD process',
  async (method) => {
    const directory = root();
    const ensureSolver = vi.fn();
    const { invoke } = setup(ensureSolver);
    expect(() => invoke(method, directory, {}, { windowId: 999 } as never)).toThrow(
      'Untrusted renderer'
    );
    expect(() => invoke(method, path.join(directory, 'unauthorized'), {})).toThrow();
    expect(mock.control).not.toHaveBeenCalled();
    const request = { mode: 'tasks', task_ids: [taskId] };
    await invoke(method, directory, request);
    expect(mock.control).toHaveBeenCalledWith(
      directory,
      method === 'cancelTasks' ? 'cancel_run' : 'resource_status',
      ...(method === 'cancelTasks' ? [request] : [])
    );
    expect(ensureSolver).not.toHaveBeenCalled();
    expect(execFile).not.toHaveBeenCalled();
    expect(spawn).not.toHaveBeenCalled();
  }
);

it.each(['timeout', 'Qt plugin'])(
  'reports a startup wait or confirmed %s error without restarting a live engine',
  async (cause) => {
    const directory = root();
    const physical = sharedEngine([directory]);
    const starting = {
      ...physical,
      status: 'starting',
      started_at: Date.now() / 1000 - (cause === 'timeout' ? 31 : 1),
    };
    write(path.join(physical.runtime_base, 'engine.json'), starting);
    if (cause === 'Qt plugin')
      fs.writeFileSync(
        path.join(physical.runtime_base, 'engine.log'),
        'Could not find the Qt platform plugin "windows"'
      );
    const { invoke } = setup();
    const state = await invoke('state', directory);
    expect(state.ok).toBe(cause === 'timeout');
    expect(state.engine.status).toBe(cause === 'timeout' ? 'starting' : 'error');
    expect(state.summary).toContain(cause === 'timeout' ? '就绪后执行' : 'Qt');
    expect(execFile).not.toHaveBeenCalled();
    expect(spawn).not.toHaveBeenCalled();
  }
);

it('requires a matching native receipt before reporting a visible hosted window', async () => {
  const directory = root();
  engine(directory);
  const { invoke } = setup();
  let settled = false;
  const response = invoke('host', directory, bounds).then((value: unknown) => {
    settled = true;
    return value;
  });
  expect(read(path.join(base(directory), 'host.json')).request_id).toEqual(expect.any(String));
  await vi.advanceTimersByTimeAsync(100);
  expect(settled).toBe(false);
  ack(directory);
  await vi.advanceTimersByTimeAsync(50);
  expect(await response).toEqual({ ok: true });
});

it.each([
  { hosted: false },
  { parent: 'different-window' },
  { visible: false },
  { bounds: { ...bounds, width: bounds.width + 1 } },
  { error: 'Native positioning failed' },
  { hosting_mode: 'file-write-only' },
  { host_window: '0' },
  { native_parent: 'unrelated-window' },
  { host_parent: 'unrelated-owner' },
  { native_window: 'different-native-instance' },
])('rejects a matching receipt with incorrect native state: %j', async (overrides) => {
  const directory = root();
  engine(directory);
  const { invoke } = setup();
  const response = invoke('host', directory, bounds);
  ack(directory, overrides);
  await vi.advanceTimersByTimeAsync(50);
  expect((await response).ok).toBe(false);
});

it('accepts a late first-show receipt for the same starting engine', async () => {
  const directory = root();
  engine(directory);
  const file = path.join(base(directory), 'engine.json');
  const ready = read(file);
  write(file, { provider: ready.provider, pid: ready.pid, status: 'starting', started_at: Date.now() / 1000 });
  const { invoke } = setup();
  let settled = false;
  const response = invoke('host', directory, bounds).then((result: { ok: boolean }) => {
    settled = true;
    return result;
  });
  const request = read(path.join(base(directory), 'host.json'));
  await vi.advanceTimersByTimeAsync(4500);
  expect(settled).toBe(false);
  write(file, ready);
  ack(directory);
  await vi.advanceTimersByTimeAsync(50);
  expect(await response).toEqual({ ok: true });
  expect(read(path.join(base(directory), 'host.json')).request_id).toBe(request.request_id);
  expect(spawn).not.toHaveBeenCalled();
});

it('ignores an old acknowledgement and times out without claiming readiness', async () => {
  const directory = root();
  engine(directory);
  const { invoke } = setup();
  const response = invoke('host', directory, bounds);
  ack(directory, { request_id: 'previous-request' });
  await vi.advanceTimersByTimeAsync(3001);
  expect((await response).ok).toBe(false);
});

it.each([
  'owner_hidden',
  'owner_minimized',
  'owner_closed',
  'invalid_parent',
  'invalid_bounds',
  'qt_owner_unavailable',
  'owner_assignment_failed',
  'parent_chain_mismatch',
  'screen_mapping_failed',
  'position_failed',
  'parent_chain_changed',
  'bounds_query_failed',
  'bounds_mismatch',
  'native_not_visible',
  'window_not_ready',
  'unsupported_platform',
  'host_exception',
  'task_running',
  'context_switching',
  'background_conversation',
])('passes native rejection %s and its readable reason through the host IPC', async (code) => {
  const directory = root();
  sharedEngine([directory]);
  const { invoke } = setup();
  const response = invoke('host', directory, bounds);
  const reason = { code, message: '原生窗口拒绝连接，保留具体原因。' };
  ack(directory, { visible: false, hosted: false, reason, error: reason.message });
  await vi.advanceTimersByTimeAsync(3001);
  expect(await response).toMatchObject({
    ok: false,
    reason,
    summary: `${reason.message} [${code}]`,
  });
});

it('waits for first-show recovery on the same request without showing the owner itself', async () => {
  const directory = root();
  engine(directory);
  const { invoke, windows } = setup();
  const show = vi.fn();
  Object.assign(windows[0], { isVisible: () => false, show });
  let settled = false;
  const response = invoke('host', directory, bounds).then((result: { ok: boolean }) => {
    settled = true;
    return result;
  });
  const request = read(path.join(base(directory), 'host.json'));
  expect(request.owner_visible).toBe(false);
  ack(directory, {
    visible: false,
    hosted: false,
    reason: { code: 'owner_hidden', message: '桌面主窗口尚未显示。' },
    error: '桌面主窗口尚未显示。',
  });
  await vi.advanceTimersByTimeAsync(500);
  expect(settled).toBe(false);
  ack(directory);
  await vi.advanceTimersByTimeAsync(50);
  expect(await response).toEqual({ ok: true });
  expect(read(path.join(base(directory), 'host.json')).request_id).toBe(request.request_id);
  expect(show).not.toHaveBeenCalled();
});

it('explicit connection retry recovers after refusal without restarting or modifying geometry', async () => {
  const directory = root();
  engine(directory);
  const { invoke } = setup();
  const first = invoke('host', directory, bounds);
  const firstId = read(path.join(base(directory), 'host.json')).request_id;
  ack(directory, {
    visible: false,
    hosted: false,
    reason: { code: 'position_failed', message: '原生窗口位置设置失败。' },
  });
  await vi.advanceTimersByTimeAsync(50);
  expect((await first).reason.code).toBe('position_failed');
  const retry = invoke('host', directory, bounds);
  expect(read(path.join(base(directory), 'host.json')).request_id).not.toBe(firstId);
  ack(directory);
  await vi.advanceTimersByTimeAsync(50);
  expect(await retry).toEqual({ ok: true });
  expect(execFile).not.toHaveBeenCalled();
  expect(spawn).not.toHaveBeenCalled();
});

it('does not trust refusal reasons from a different runtime or conversation', async () => {
  const directory = root();
  sharedEngine([directory]);
  const { invoke } = setup();
  const response = invoke('host', directory, bounds);
  ack(directory, {
    runtime_id: 'another-runtime',
    visible: false,
    hosted: false,
    reason: { code: 'owner_hidden', message: 'Other project reason' },
  });
  await vi.advanceTimersByTimeAsync(50);
  expect((await response).reason.code).toBe('context_mismatch');
});

it('acknowledges the latest scaled bounds and supersedes an older resize request', async () => {
  const directory = root();
  engine(directory);
  const { invoke, events } = setup();
  events[0].sender.getZoomFactor.mockReturnValue(1.5);
  const older = invoke('host', directory, bounds);
  const latest = invoke('host', directory, { ...bounds, width: 600 });
  const request = read(path.join(base(directory), 'host.json'));
  expect(request).toMatchObject({ x: 600, y: 90, width: 900, height: 630 });
  ack(directory);
  await vi.advanceTimersByTimeAsync(50);
  expect((await older).ok).toBe(false);
  expect(await latest).toEqual({ ok: true });
});

it('returns unavailable for visible requests without an engine and allows a no-op hide', async () => {
  const directory = root();
  const { invoke } = setup();
  expect((await invoke('host', directory, bounds)).ok).toBe(false);
  expect(await invoke('host', directory, null)).toEqual({ ok: true });
  expect(execFile).not.toHaveBeenCalled();
  expect(spawn).not.toHaveBeenCalled();
});

it('keeps host control fields separate from supplied viewport dimensions', async () => {
  const directory = root();
  engine(directory);
  const { invoke } = setup();
  const response = invoke('host', directory, {
    ...bounds,
    quit: true,
    parent: 'other',
    visible: false,
  });
  const request = read(path.join(base(directory), 'host.json'));
  expect(request).toMatchObject({ visible: true, parent: '1001' });
  expect(request).not.toHaveProperty('quit');
  ack(directory);
  await vi.advanceTimersByTimeAsync(50);
  expect((await response).ok).toBe(true);
});

it('forwards normalized native colors independently of viewport zoom and control fields', async () => {
  const directory = root();
  engine(directory);
  const { events } = setup();
  events[0].sender.getZoomFactor.mockReturnValue(1.5);
  const response = mock.handlers.get('geometry:host')!(events[0], directory, bounds, {
    ...appearance,
    quit: true,
    parent: 'unrelated',
    stylesheet: 'untrusted Qt source',
  });
  const request = read(path.join(base(directory), 'host.json'));
  expect(request).toMatchObject({ visible: true, parent: '1001', width: 750 });
  expect(request.appearance).toEqual(
    Object.fromEntries(Object.entries(appearance).map(([key, value]) => [key, value.toLowerCase()]))
  );
  expect(request).not.toHaveProperty('quit');
  ack(directory);
  await vi.advanceTimersByTimeAsync(50);
  expect(await response).toEqual({ ok: true });
});

it.each([
  null,
  [],
  {},
  { ...appearance, theme: 'arbitrary' },
  { ...appearance, background: 'url(file:///private)' },
  { ...appearance, text: '#ffffff; padding: 999px' },
  { ...appearance, accent: '#fff' },
])('rejects unusable native appearance before altering the host: %j', async (invalid) => {
  const directory = root();
  const { events } = setup();
  await expect(
    mock.handlers.get('geometry:host')!(events[0], directory, bounds, invalid)
  ).rejects.toThrow('主题');
  expect(fs.existsSync(path.join(base(directory), 'host.json'))).toBe(false);
});

it('does not report a synchronized native UI when the native theme failed', async () => {
  const directory = root();
  engine(directory);
  const { events } = setup();
  const response = mock.handlers.get('geometry:host')!(events[0], directory, bounds, appearance);
  ack(directory, { appearance_error: 'Native appearance failed' });
  await vi.advanceTimersByTimeAsync(50);
  expect(await response).toMatchObject({ ok: false, summary: expect.stringContaining('外观') });
});

it.each([
  { ...bounds, width: 0 },
  { ...bounds, height: -1 },
  { ...bounds, x: Number.NaN },
  { ...bounds, y: Number.POSITIVE_INFINITY },
  { x: 10, y: 10, width: 20 },
  undefined,
])('rejects incomplete or unusable bounds before writing a host request: %j', async (invalid) => {
  const directory = root();
  const { invoke } = setup();
  await expect(invoke('host', directory, invalid)).rejects.toThrow('尺寸');
  expect(fs.existsSync(path.join(base(directory), 'host.json'))).toBe(false);
});

it('authenticates every IPC action and rejects an unknown project', async () => {
  const directory = root();
  const { invoke } = setup();
  const untrusted = { windowId: 99, sender: { getZoomFactor: vi.fn(() => 1) } };
  expect(() => invoke('state', directory, undefined, untrusted)).toThrow('Untrusted');
  expect(() => invoke('command', directory, { action: 'fit' }, untrusted)).toThrow('Untrusted');
  await expect(invoke('host', directory, bounds, untrusted)).rejects.toThrow('Untrusted');
  expect(() => invoke('state', directory + '-unowned')).toThrow('项目');
  await expect(invoke('host', directory + '-unowned', bounds)).rejects.toThrow('项目');
  expect(() => invoke('command', directory + '-unowned', { action: 'fit' })).toThrow('项目');
  expect(fs.existsSync(path.join(base(directory), 'host.json'))).toBe(false);
});

it('reads native state cheaply and distinguishes verified process death from unavailable health checks', async () => {
  const directory = root();
  engine(directory);
  write(path.join(directory, '.particraft/geometry/current.json'), {
    provider: 'native',
    task_id: taskId,
  });
  write(path.join(base(directory), 'tasks', `${taskId}.json`), {
    task_id: taskId,
    status: 'running',
  });
  write(path.join(base(directory), 'document.json'), {
    revision: 3,
    documents: [{ name: 'ActualDocument' }],
  });
  const { invoke } = setup();
  expect(await invoke('state', directory)).toMatchObject({
    ok: true,
    task: { status: 'running' },
    document: { revision: 3 },
  });
  mock.identityStatus.mockReturnValue('unknown');
  expect(await invoke('state', directory)).toMatchObject({
    engine: { status: 'unknown', health_error: expect.any(String) },
    task: { status: 'running' },
  });
  mock.identityStatus.mockReturnValue('stopped');
  expect(await invoke('state', directory)).toMatchObject({
    ok: false,
    engine: { status: 'stopped' },
    task: { status: 'failed' },
  });
  expect(execFile).not.toHaveBeenCalled();
  expect(spawn).not.toHaveBeenCalled();
  expect(vi.mocked(process.kill).mock.calls.every(([, signal]) => signal === 0)).toBe(true);
});

it('hides the previous provider before showing the next project window', async () => {
  const first = root();
  const second = root('another-provider');
  engine(first);
  engine(second, 'another-provider');
  const { invoke } = setup();
  const initial = invoke('host', first, bounds);
  ack(first);
  await vi.advanceTimersByTimeAsync(50);
  expect((await initial).ok).toBe(true);
  const switched = invoke('host', second, bounds);
  expect(read(path.join(base(first), 'host.json')).visible).toBe(false);
  expect(fs.existsSync(path.join(base(second, 'another-provider'), 'host.json'))).toBe(false);
  ack(first);
  await vi.advanceTimersByTimeAsync(50);
  ack(second, {}, 'another-provider');
  await vi.advanceTimersByTimeAsync(50);
  expect((await switched).ok).toBe(true);
});

it('merges only physical runtime state while retaining each project model, task, and reference scope', async () => {
  const first = root();
  const second = root();
  const shared = sharedEngine([first, second]);
  write(path.join(shared.runtime_base, 'engine.json'), {
    ...shared,
    active_directory: second,
    context_generation: 9,
    native_window: '4000',
    document: { label: 'Must not leak shared data' },
  });
  write(path.join(base(first), 'document.json'), { label: 'First model', revision: 3 });
  write(path.join(base(second), 'document.json'), { label: 'Second model', revision: 8 });
  write(path.join(base(first), 'references.json'), { items: [{ id: 'first-face' }] });
  write(path.join(base(second), 'references.json'), { items: [{ id: 'second-face' }] });
  const { invoke } = setup();
  expect(await invoke('state', first)).toMatchObject({
    engine: {
      runtime_id: 'runtime-1',
      active_directory: second,
      context_generation: 9,
      native_window: '4000',
    },
    document: { label: 'First model', revision: 3 },
    references: [{ id: 'first-face' }],
  });
  expect(await invoke('state', second)).toMatchObject({
    document: { label: 'Second model', revision: 8 },
    references: [{ id: 'second-face' }],
  });
  expect(execFile).not.toHaveBeenCalled();
});

it('switches projects inside the same native runtime without hiding or launching it', async () => {
  const first = root();
  const second = root();
  const shared = sharedEngine([first, second]);
  const { invoke, events } = setup();
  const initial = invoke('host', first, bounds);
  ack(first);
  await vi.advanceTimersByTimeAsync(50);
  await initial;
  const previous = read(path.join(base(first), 'host.json'));
  const switched = mock.handlers.get('geometry:host')!(events[0], second, bounds, appearance);
  await vi.advanceTimersByTimeAsync(0);
  const control = read(path.join(shared.runtime_base, 'control.json'));
  expect(control).toMatchObject({
    directory: second,
    visible: true,
    width: 500,
    appearance: { theme: 'dark' },
  });
  expect(control.request_id).toBe(read(path.join(base(second), 'host.json')).request_id);
  expect(read(path.join(base(first), 'host.json'))).toEqual(previous);
  expect(await invoke('host', first, null)).toEqual({ ok: true });
  expect(read(path.join(shared.runtime_base, 'control.json'))).toEqual(control);
  ack(second);
  await vi.advanceTimersByTimeAsync(50);
  expect(await switched).toEqual({ ok: true });
  expect(execFile).not.toHaveBeenCalled();
  expect(spawn).not.toHaveBeenCalled();
});

it.each([
  { runtime_id: 'old-runtime' },
  { active_directory: 'unverified-relative-directory' },
  { active_directory: path.resolve(os.tmpdir(), 'other-native-project') },
  { context_generation: 999 },
])('rejects a native window receipt for the wrong shared context: %j', async (overrides) => {
  const directory = root();
  sharedEngine([directory]);
  const { invoke } = setup();
  const response = invoke('host', directory, bounds);
  ack(directory, overrides);
  await vi.advanceTimersByTimeAsync(50);
  expect(await response).toMatchObject({ ok: false, summary: expect.stringContaining('当前项目') });
});

it('keeps a shared runtime attached after the previous desktop closes or sends late cleanup', async () => {
  const first = root();
  const second = root();
  const shared = sharedEngine([first, second]);
  const { invoke, events, windows } = setup();
  const initial = invoke('host', first, bounds);
  ack(first);
  await vi.advanceTimersByTimeAsync(50);
  await initial;
  const transferred = invoke('host', second, bounds, events[1]);
  ack(second);
  await vi.advanceTimersByTimeAsync(50);
  await transferred;
  const control = read(path.join(shared.runtime_base, 'control.json'));
  expect(await invoke('host', first, null)).toEqual({ ok: true });
  windows[0].callbacks.get('closed')?.();
  await vi.advanceTimersByTimeAsync(0);
  expect(read(path.join(shared.runtime_base, 'control.json'))).toEqual(control);
  expect(control).toMatchObject({ directory: second, parent: '1002', visible: true });
  windows[1].callbacks.get('closed')?.();
  await vi.advanceTimersByTimeAsync(0);
  expect(read(path.join(shared.runtime_base, 'control.json'))).toMatchObject({
    directory: second,
    visible: false,
  });
});

it('confirms one shutdown per physical shared runtime using its latest active directory', async () => {
  const first = root();
  const second = root();
  const shared = sharedEngine([first, second]);
  const { invoke, lifecycle } = setup();
  for (const directory of [first, second]) {
    const response = invoke('host', directory, bounds);
    ack(directory);
    await vi.advanceTimersByTimeAsync(50);
    await response;
  }
  await lifecycle.prepareQuit();
  expect(mock.shutdown).toHaveBeenCalledExactlyOnceWith(
    {
      directory: second,
      engine: expect.objectContaining({ runtime_id: shared.runtime_id, active_directory: second }),
    },
    true
  );
  expect(execFile).not.toHaveBeenCalled();
});

it('shuts down the current managed runtime context even when its panel never attached', async () => {
  const first = root();
  const second = root();
  const shared = sharedEngine([first, second]);
  const { invoke, lifecycle } = setup();
  await invoke('open', first);
  write(path.join(shared.runtime_base, 'engine.json'), {
    ...shared,
    active_directory: second,
    context_generation: 2,
  });
  await lifecycle.prepareQuit();
  expect(mock.shutdown).toHaveBeenCalledExactlyOnceWith(
    {
      directory: second,
      engine: expect.objectContaining({ active_directory: second, context_generation: 2 }),
    },
    true
  );
  expect(fs.existsSync(path.join(base(first), 'host.json'))).toBe(false);
  expect(execFile).not.toHaveBeenCalled();
});

it('does not merge a different runtime identity or write a project-supplied external control path', async () => {
  const directory = root();
  const shared = sharedEngine([directory]);
  write(path.join(shared.runtime_base, 'engine.json'), {
    ...shared,
    runtime_id: 'foreign-runtime',
    native_window: 'foreign',
  });
  const { invoke } = setup();
  expect((await invoke('state', directory)).engine.native_window).toBe('2000');
  expect((await invoke('state', directory)).engine.status).toBe('stopped');
  const outside = path.join(directory, 'user-reports');
  write(path.join(base(directory), 'engine.json'), { ...shared, runtime_base: outside });
  write(path.join(outside, 'engine.json'), { ...shared, native_window: 'foreign' });
  const response = invoke('host', directory, bounds);
  ack(directory);
  await vi.advanceTimersByTimeAsync(50);
  expect((await response).ok).toBe(false);
  expect(fs.existsSync(path.join(outside, 'control.json'))).toBe(false);
});

it('ignores a late previous-chat hide while waiting to attach the next project', async () => {
  const first = root();
  const second = root();
  engine(first);
  engine(second);
  const { invoke } = setup();
  const initial = invoke('host', first, bounds);
  ack(first);
  await vi.advanceTimersByTimeAsync(50);
  await initial;
  const switched = invoke('host', second, bounds);
  const previousHide = read(path.join(base(first), 'host.json'));
  expect(previousHide.visible).toBe(false);
  expect(await invoke('host', first, null)).toEqual({ ok: true });
  expect(read(path.join(base(first), 'host.json'))).toEqual(previousHide);
  ack(first);
  await vi.advanceTimersByTimeAsync(50);
  ack(second);
  await vi.advanceTimersByTimeAsync(50);
  expect(await switched).toEqual({ ok: true });
  const current = read(path.join(base(second), 'host.json'));
  expect(await invoke('host', first, null)).toEqual({ ok: true });
  expect(read(path.join(base(second), 'host.json'))).toEqual(current);
  expect(current).toMatchObject({ visible: true, parent: '1001' });
  expect(execFile).not.toHaveBeenCalled();
  expect(spawn).not.toHaveBeenCalled();
});

it('does not let the previous desktop hide a native surface transferred to another window', async () => {
  const directory = root();
  engine(directory);
  const { invoke, events } = setup();
  const first = invoke('host', directory, bounds);
  ack(directory);
  await vi.advanceTimersByTimeAsync(50);
  await first;
  const transferred = invoke('host', directory, bounds, events[1]);
  ack(directory);
  await vi.advanceTimersByTimeAsync(50);
  await transferred;
  const latest = read(path.join(base(directory), 'host.json'));
  expect(await invoke('host', directory, null)).toEqual({ ok: true });
  expect(read(path.join(base(directory), 'host.json'))).toEqual(latest);
  expect(latest).toMatchObject({ visible: true, parent: '1002' });
});

it('does not overwrite a newer viewport when an old Windows file replacement resumes', async () => {
  const directory = root();
  engine(directory);
  const { invoke } = setup();
  const rename = fs.renameSync.bind(fs);
  const attempted = vi.spyOn(fs, 'renameSync').mockImplementationOnce(() => {
    throw Object.assign(new Error('fixture sharing conflict'), { code: 'EPERM' });
  });
  attempted.mockImplementation(rename);
  const old = invoke('host', directory, bounds);
  const latest = invoke('host', directory, { ...bounds, width: 650 });
  const request = read(path.join(base(directory), 'host.json'));
  ack(directory);
  await vi.advanceTimersByTimeAsync(100);
  expect((await old).ok).toBe(false);
  expect(await latest).toEqual({ ok: true });
  expect(read(path.join(base(directory), 'host.json'))).toEqual(request);
  expect(request.width).toBe(650);
  expect(fs.readdirSync(base(directory)).some((name) => name.endsWith('.tmp'))).toBe(false);
});

it('does not hide a native window transferred to another desktop window when its old owner closes', async () => {
  const directory = root();
  engine(directory);
  const { invoke, events, windows } = setup();
  const first = invoke('host', directory, bounds);
  ack(directory);
  await vi.advanceTimersByTimeAsync(50);
  await first;
  const second = invoke('host', directory, bounds, events[1]);
  ack(directory);
  await vi.advanceTimersByTimeAsync(50);
  await second;
  windows[0].callbacks.get('closed')?.();
  expect(read(path.join(base(directory), 'host.json'))).toMatchObject({
    visible: true,
    parent: '1002',
  });
  windows[1].callbacks.get('closed')?.();
  expect(read(path.join(base(directory), 'host.json')).visible).toBe(false);
});

it('confirms shutdown for every managed provider including closed-window history', async () => {
  const directory = root();
  const other = root();
  engine(directory);
  engine(directory, 'alternative');
  engine(other);
  const { invoke, windows, lifecycle } = setup();
  await invoke('open', directory);
  write(path.join(directory, '.particraft/geometry/current.json'), { provider: 'alternative' });
  await invoke('open', directory);
  await invoke('open', other);
  windows[0].callbacks.get('closed')?.();
  await lifecycle.prepareQuit();
  expect(mock.shutdown).toHaveBeenCalledTimes(3);
  expect(
    mock.shutdown.mock.calls.map(([target]) => [target.directory, target.engine.provider])
  ).toEqual([
    [directory, 'native'],
    [directory, 'alternative'],
    [other, 'native'],
  ]);
  expect(mock.shutdown.mock.calls.every(([, save]) => save === true)).toBe(true);
  expect(execFile).not.toHaveBeenCalled();
  expect(spawn).not.toHaveBeenCalled();
});

it('keeps native providers running when another listener prevents quitting', async () => {
  const directory = root();
  engine(directory);
  const { invoke } = setup();
  await invoke('open', directory);
  const event = { defaultPrevented: false };
  mock.events.get('before-quit')?.(event);
  event.defaultPrevented = true;
  await vi.advanceTimersByTimeAsync(0);
  expect(mock.shutdown).not.toHaveBeenCalled();
  mock.events.get('before-quit')?.({ defaultPrevented: false });
  await vi.advanceTimersByTimeAsync(0);
  expect(mock.shutdown).toHaveBeenCalledExactlyOnceWith(
    { directory, engine: expect.objectContaining({ pid: 4242 }) },
    true
  );
});

function stubOpen() {
  const inputs: Buffer[] = [];
  const callbacks: Array<(error: Error | null, stdout: string, stderr: string) => void> = [];
  vi.mocked(execFile).mockImplementation(((...args: any[]) => {
    callbacks.push(args.at(-1));
    return { stdin: { on: vi.fn(), end: (input: Buffer) => inputs.push(input) } };
  }) as any);
  return { inputs, callbacks };
}

it('opens a stopped native workspace once using isolated UTF-8 request/output and does not enqueue old work', async () => {
  const directory = root();
  write(path.join(directory, '.particraft/geometry/current.json'), {
    provider: 'native',
    task_id: taskId,
  });
  const oldTask = { task_id: taskId, status: 'failed', source_path: 'retained.py' };
  write(path.join(base(directory), 'tasks', `${taskId}.json`), oldTask);
  const { invoke } = setup();
  const { inputs, callbacks } = stubOpen();
  const first = invoke('open', directory);
  const second = invoke('open', directory);
  expect(first).toBe(second);
  expect(execFile).toHaveBeenCalledTimes(1);
  expect(inputs[0]).toBeInstanceOf(Buffer);
  expect(JSON.parse(inputs[0].toString('utf8'))).toEqual({
    directory,
    method: 'start',
    args: { provider: 'native' },
  });
  const call = vi.mocked(execFile).mock.calls[0] as any[];
  expect(call[0]).toBe('fixture/python.exe');
  expect(call[1]).toEqual(['-I', '-m', 'tianix_solver_mcp.native_geometry']);
  expect({
    encoding: call[2].encoding,
    windowsHide: call[2].windowsHide,
    runtime: call[2].env.PARTICRAFT_RUNTIME_ROOT,
    requireHost: call[2].env.PARTICRAFT_GEOMETRY_REQUIRE_HOST,
    ioEncoding: call[2].env.PYTHONIOENCODING,
  }).toEqual({
    encoding: 'utf8',
    windowsHide: true,
    runtime: 'fixture/runtime',
    requireHost: '1',
    ioEncoding: 'utf-8',
  });
  callbacks[0](null, JSON.stringify({ provider: 'native', pid: 1234, status: 'starting' }), '');
  expect(await first).toMatchObject({ ok: true, engine: { status: 'starting' } });
  expect(await second).toMatchObject({ ok: true });
  expect(read(path.join(base(directory), 'tasks', `${taskId}.json`))).toEqual(oldTask);
  expect(read(path.join(directory, '.particraft/geometry/current.json')).task_id).toBe(taskId);
});

it('respects an explicit provider and removes the previous provider task from the display pointer', async () => {
  const directory = root();
  write(path.join(directory, '.particraft/geometry/current.json'), {
    provider: 'native',
    task_id: taskId,
  });
  const { invoke } = setup();
  const { inputs, callbacks } = stubOpen();
  const response = invoke('open', directory, 'alternative');
  expect(JSON.parse(inputs[0].toString('utf8')).args.provider).toBe('alternative');
  callbacks[0](
    null,
    JSON.stringify({ provider: 'alternative', pid: 1234, status: 'starting' }),
    ''
  );
  expect((await response).ok).toBe(true);
  expect(read(path.join(directory, '.particraft/geometry/current.json'))).toEqual({
    provider: 'alternative',
  });
});

it('reuses a live native instance and never starts a second process after an unverified health error', async () => {
  const directory = root();
  engine(directory);
  const { invoke } = setup();
  expect(await invoke('open', directory)).toMatchObject({ ok: true, engine: { pid: 4242 } });
  mock.identityStatus.mockReturnValue('unknown');
  expect(await invoke('open', directory)).toMatchObject({ ok: false });
  expect(execFile).not.toHaveBeenCalled();
});

it('rebinds an errored live context through the SDK and waits for the same runtime to become ready', async () => {
  const directory = root();
  const shared = sharedEngine([directory]);
  const failed = { ...shared, status: 'error', error: '保存的原生模型无法恢复。' };
  write(path.join(shared.runtime_base, 'engine.json'), failed);
  const { invoke } = setup();
  const { inputs, callbacks } = stubOpen();
  expect(await invoke('state', directory)).toMatchObject({
    ok: false,
    engine: { status: 'error', error: failed.error },
  });
  let settled = false;
  const response = invoke('open', directory);
  response.then(() => {
    settled = true;
  });
  expect(invoke('open', directory)).toBe(response);
  expect(JSON.parse(inputs[0].toString('utf8'))).toEqual({
    directory,
    method: 'start',
    args: { provider: 'native' },
  });
  callbacks[0](null, JSON.stringify(failed), '');
  await vi.advanceTimersByTimeAsync(100);
  expect(settled).toBe(false);
  write(path.join(shared.runtime_base, 'engine.json'), { ...shared, context_generation: 2 });
  await vi.advanceTimersByTimeAsync(50);
  expect(await response).toMatchObject({
    ok: true,
    engine: { pid: 4242, runtime_id: shared.runtime_id, status: 'ready', context_generation: 2 },
  });
  expect((await invoke('state', directory)).engine.error).toBeUndefined();
  expect(execFile).toHaveBeenCalledTimes(1);
  expect(spawn).not.toHaveBeenCalled();
  expect(vi.mocked(process.kill).mock.calls.every(([, signal]) => signal === 0)).toBe(true);
});

it('reports a new context restoration error once without retrying or replacing its live process', async () => {
  const directory = root();
  const shared = sharedEngine([directory]);
  const failed = { ...shared, status: 'error', error: '原生模型恢复失败。' };
  write(path.join(shared.runtime_base, 'engine.json'), failed);
  const { invoke } = setup();
  const { callbacks } = stubOpen();
  const response = invoke('open', directory);
  callbacks[0](null, JSON.stringify(failed), '');
  await vi.advanceTimersByTimeAsync(50);
  write(path.join(shared.runtime_base, 'engine.json'), {
    ...failed,
    context_generation: 2,
    error: '原生文件已损坏。',
  });
  await vi.advanceTimersByTimeAsync(50);
  expect(await response).toMatchObject({
    ok: false,
    error: '原生文件已损坏。',
    engine: { pid: 4242, status: 'error' },
  });
  await vi.advanceTimersByTimeAsync(1000);
  expect(execFile).toHaveBeenCalledTimes(1);
  expect(spawn).not.toHaveBeenCalled();
});

it('preserves a pending error-context reload when the unavailable panel emits its no-op hide', async () => {
  const directory = root();
  const shared = sharedEngine([directory]);
  write(path.join(shared.runtime_base, 'engine.json'), {
    ...shared,
    status: 'error',
    error: '模型恢复失败。',
  });
  const reload = { request_id: 'explicit-reload', directory, visible: false, reload: true };
  write(path.join(shared.runtime_base, 'control.json'), reload);
  const { invoke } = setup();
  expect(await invoke('host', directory, null)).toEqual({ ok: true });
  expect(read(path.join(shared.runtime_base, 'control.json'))).toEqual(reload);
  mock.events.get('before-quit')?.({ defaultPrevented: false });
  await vi.advanceTimersByTimeAsync(0);
  expect(mock.shutdown).toHaveBeenCalledExactlyOnceWith(
    { directory, engine: expect.objectContaining({ status: 'error' }) },
    true
  );
  expect(execFile).not.toHaveBeenCalled();
});

it('does not let an older provider startup overwrite the latest display selection', async () => {
  const directory = root();
  const { invoke } = setup();
  const { callbacks } = stubOpen();
  const first = invoke('open', directory, 'first');
  const latest = invoke('open', directory, 'latest');
  callbacks[1](null, JSON.stringify({ provider: 'latest', pid: 1235, status: 'starting' }), '');
  await latest;
  callbacks[0](null, JSON.stringify({ provider: 'first', pid: 1234, status: 'starting' }), '');
  await first;
  expect(read(path.join(directory, '.particraft/geometry/current.json'))).toEqual({
    provider: 'latest',
  });
});

it('recognizes the old capacity-only startup refusal without hiding real load failures', async () => {
  const directory = root();
  const file = path.join(base(directory), 'engine.json');
  const { invoke } = setup();
  write(file, {
    provider: 'native',
    pid: 0,
    status: 'error',
    launch_failed: true,
    error: '原生引擎启动失败：原生视图进程已达到当前内存档位上限；请稍后打开。',
  });
  expect((await invoke('state', directory)).engine).toMatchObject({
    status: 'waiting',
    capacity_wait: true,
  });
  write(file, {
    provider: 'native',
    pid: 0,
    status: 'error',
    launch_failed: true,
    error: 'Qt plugin failed',
  });
  expect((await invoke('state', directory)).engine).toMatchObject({
    status: 'error',
    error: 'Qt plugin failed',
  });
});

it('keeps capacity rejection recoverable and does not treat its absent PID as a failed process', async () => {
  const directory = root();
  const { invoke, lifecycle } = setup();
  const { callbacks } = stubOpen();
  const opening = invoke('open', directory);
  callbacks[0](
    null,
    JSON.stringify({
      ok: false,
      pending: true,
      summary: 'capacity is in use',
      reason: { code: 'native_gui_capacity', retryable: true },
    }),
    ''
  );
  expect(await opening).toMatchObject({
    ok: false,
    engine: { pid: 0, status: 'waiting', capacity_wait: true },
  });
  expect((await invoke('state', directory)).engine).toMatchObject({
    status: 'waiting',
    capacity_wait: true,
  });
  const retry = invoke('open', directory);
  expect(execFile).toHaveBeenCalledTimes(2);
  callbacks[1](null, JSON.stringify({ provider: 'native', pid: 1234, status: 'starting' }), '');
  expect(await retry).toMatchObject({ ok: true });
  await lifecycle.prepareQuit();
  expect(mock.shutdown).not.toHaveBeenCalled(); // Only the fixture's PID-less durable wait exists.
});

it('quits after a rejected launch without inventing a process to save or stop', async () => {
  const rejected = root();
  const running = root();
  engine(running);
  const { invoke, lifecycle } = setup();
  const { callbacks } = stubOpen();
  const failed = invoke('open', rejected);
  callbacks[0](new Error('capacity'), '', 'native view capacity reached');
  expect(await failed).toMatchObject({ ok: false });
  expect((await invoke('state', rejected)).engine).toMatchObject({ pid: 0, launch_failed: true });
  await invoke('open', running);
  await lifecycle.prepareQuit();
  expect(mock.shutdown).toHaveBeenCalledExactlyOnceWith(
    { directory: running, engine: expect.objectContaining({ pid: 4242 }) },
    true
  );
});

it('clears only the pending startup promise after failure so a user can explicitly retry', async () => {
  const directory = root();
  const { invoke } = setup();
  const { callbacks } = stubOpen();
  const failed = invoke('open', directory);
  callbacks[0](new Error('fixture launch failure'), '', 'fixture diagnostic');
  expect(await failed).toMatchObject({ ok: false, error: 'fixture diagnostic' });
  expect((await invoke('state', directory)).engine).toMatchObject({
    status: 'error',
    pid: 0,
    error: expect.stringContaining('fixture diagnostic'),
  });
  expect(execFile).toHaveBeenCalledTimes(1);
  const retried = invoke('open', directory);
  expect(execFile).toHaveBeenCalledTimes(2);
  callbacks[1](null, JSON.stringify({ provider: 'native', pid: 1234, status: 'starting' }), '');
  expect((await retried).ok).toBe(true);
});

it('saves and restarts only the failed engine owned by this conversation', async () => {
  const directory = root();
  const shared = sharedEngine([directory]);
  const failed = {
    ...shared,
    status: 'error',
    runtime_scope: 'project',
    runtime_directory: directory,
    process_identity: { created_token: 'verified-1', executable: 'PartiCraft.exe' },
  };
  write(path.join(shared.runtime_base, 'engine.json'), failed);
  write(path.join(base(directory), 'engine.json'), failed);
  const { events } = setup();
  const { callbacks } = stubOpen();
  mock.shutdown.mockImplementationOnce(async () => {
    mock.identityStatus.mockReturnValue('stopped');
  });
  const open = mock.handlers.get('geometry:open')!;
  const first = open(events[0], directory, 'native', { restartFailed: true });
  expect(open(events[0], directory, 'native', { restartFailed: true })).toBe(first);
  await Promise.resolve();
  await Promise.resolve();
  expect(mock.shutdown).toHaveBeenCalledExactlyOnceWith(
    { directory, engine: expect.objectContaining({ pid: shared.pid }) },
    true
  );
  callbacks[0](null, JSON.stringify({ provider: 'native', pid: 8000, status: 'starting' }), '');
  expect(await first).toMatchObject({ ok: true, engine: { pid: 8000 } });
});

it.each(['legacy-shared', 'different-owner'])(
  'refuses retry shutdown for %s engines',
  async (kind) => {
    const directory = root();
    const shared = sharedEngine([directory]);
    const failed = {
      ...shared,
      status: 'error',
      runtime_scope: kind === 'legacy-shared' ? 'shared' : 'project',
      runtime_directory: kind === 'different-owner' ? directory + '-other' : directory,
    };
    write(path.join(shared.runtime_base, 'engine.json'), failed);
    write(path.join(base(directory), 'engine.json'), failed);
    const { events } = setup();
    const result = await mock.handlers.get('geometry:open')!(events[0], directory, 'native', {
      restartFailed: true,
    });
    expect(result).toMatchObject({ ok: false, summary: expect.stringContaining('不属于本对话') });
    expect(mock.shutdown).not.toHaveBeenCalled();
    expect(execFile).not.toHaveBeenCalled();
  }
);

it('can explicitly restart an exactly owned pre-window plugin failure without discarding a ready CAD session', async () => {
  const directory = root();
  const shared = sharedEngine([directory]);
  const starting = {
    ...shared,
    native_window: undefined,
    status: 'starting',
    started_at: Date.now() / 1000 - 31,
    runtime_scope: 'project',
    runtime_directory: directory,
    process_identity: { created_token: 'only-this-incarnation', executable: 'PartiCraft.exe' },
  };
  write(path.join(shared.runtime_base, 'engine.json'), starting);
  write(path.join(base(directory), 'engine.json'), starting);
  fs.writeFileSync(
    path.join(shared.runtime_base, 'engine.log'),
    'Could not find the Qt platform plugin "windows"'
  );
  const { events } = setup();
  const { callbacks } = stubOpen();
  mock.shutdown.mockImplementationOnce(async () => {
    mock.identityStatus.mockReturnValue('stopped');
  });
  const response = mock.handlers.get('geometry:open')!(events[0], directory, 'native', {
    restartFailed: true,
  });
  await Promise.resolve();
  await Promise.resolve();
  expect(mock.shutdown).toHaveBeenCalledExactlyOnceWith(
    { directory, engine: expect.objectContaining({ pid: shared.pid }) },
    false
  );
  callbacks[0](null, JSON.stringify({ provider: 'native', pid: 9000, status: 'starting' }), '');
  expect(await response).toMatchObject({ ok: true });
});

it('does not launch a replacement when saving a previously ready failed session is unconfirmed', async () => {
  const directory = root();
  const shared = sharedEngine([directory]);
  const failed = {
    ...shared,
    status: 'error',
    runtime_scope: 'project',
    runtime_directory: directory,
  };
  write(path.join(shared.runtime_base, 'engine.json'), failed);
  write(path.join(base(directory), 'engine.json'), failed);
  const { events } = setup();
  mock.shutdown.mockRejectedValueOnce(new Error('保存退出未确认'));
  const result = await mock.handlers.get('geometry:open')!(events[0], directory, 'native', {
    restartFailed: true,
  });
  expect(result).toMatchObject({ ok: false, summary: '保存退出未确认' });
  expect(execFile).not.toHaveBeenCalled();
});

it.each(['not-json', JSON.stringify({ provider: 'different', pid: 1234 })])(
  'rejects unusable startup receipts: %s',
  async (output) => {
    const directory = root();
    const { invoke } = setup();
    const { callbacks } = stubOpen();
    const response = invoke('open', directory);
    callbacks[0](null, output, '');
    expect((await response).ok).toBe(false);
  }
);

it('validates selected ids against authoritative project references while keeping old revisions available for Agent review', async () => {
  const directory = root();
  const first = { id: 'ref-old', revision: 1, object: 'Hole', label: '历史圆孔' };
  const second = { id: 'ref-other', revision: 10, object: 'Body', label: '另一特征' };
  write(path.join(base(directory), 'references.json'), { items: [first, second] });
  write(path.join(base(directory), 'document.json'), { revision: 20 });
  const { invoke } = setup();
  expect(invoke('selectReferences', directory, ['ref-old', 'ref-old'])).toEqual({ ok: true });
  expect(read(path.join(base(directory), 'selected-references.json'))).toEqual({ items: [first] });
  expect((await invoke('state', directory)).selected_references).toEqual([first]);
  expect(() => invoke('selectReferences', directory, ['ref-forged'])).toThrow('引用');
  expect(read(path.join(base(directory), 'selected-references.json'))).toEqual({ items: [first] });
  expect(invoke('selectReferences', directory, [])).toEqual({ ok: true });
  expect((await invoke('state', directory)).selected_references).toEqual([]);
});

it('uses the selected profile data root while rejecting an unrelated shared runtime', async () => {
  const directory = root();
  const physical = sharedEngine([directory]);
  mock.dataRoot = path.join(directory, 'isolated-profile');
  const runtime_base = path.join(mock.dataRoot, 'native-geometry', 'native-0123456789abcdef');
  const isolated = { ...physical, runtime_base };
  write(path.join(base(directory), 'engine.json'), isolated);
  write(path.join(runtime_base, 'engine.json'), isolated);
  const { invoke } = setup();
  expect(await invoke('state', directory)).toMatchObject({
    engine: { status: 'ready', runtime_base },
  });
  write(path.join(base(directory), 'engine.json'), physical);
  expect(await invoke('state', directory)).toMatchObject({
    engine: { status: 'unknown', health_error: expect.stringContaining('无法校验') },
  });
  expect(spawn).not.toHaveBeenCalled();
  expect(execFile).not.toHaveBeenCalled();
});

it('rejects unauthorized recovery and selected-reference requests before file changes or subprocess startup', async () => {
  const directory = root();
  const { invoke } = setup();
  const untrusted = { windowId: 99, sender: { getZoomFactor: vi.fn(() => 1) } };
  expect(() => invoke('open', directory, undefined, untrusted)).toThrow('Untrusted');
  expect(() => invoke('selectReferences', directory, [], untrusted)).toThrow('Untrusted');
  expect(() => invoke('open', directory + '-unowned')).toThrow('项目');
  expect(() => invoke('selectReferences', directory + '-unowned', [])).toThrow('项目');
  expect(() => invoke('selectReferences', directory, [123])).toThrow('选择');
  expect(execFile).not.toHaveBeenCalled();
  expect(fs.existsSync(path.join(base(directory), 'selected-references.json'))).toBe(false);
});

it('retries a transient Windows replacement conflict without blocking the event loop', async () => {
  const directory = root();
  engine(directory);
  const { invoke } = setup();
  const rename = fs.renameSync.bind(fs);
  const sharingError = Object.assign(new Error('fixture sharing conflict'), { code: 'EPERM' });
  const attempted = vi.spyOn(fs, 'renameSync').mockImplementationOnce(() => {
    throw sharingError;
  });
  attempted.mockImplementation(rename);
  const response = invoke('host', directory, bounds);
  expect(fs.existsSync(path.join(base(directory), 'host.json'))).toBe(false);
  await vi.advanceTimersByTimeAsync(20);
  ack(directory);
  await vi.advanceTimersByTimeAsync(50);
  expect((await response).ok).toBe(true);
  expect(attempted).toHaveBeenCalledTimes(2);
  expect(fs.readdirSync(base(directory)).some((name) => name.endsWith('.tmp'))).toBe(false);
});

it('does not retry a non-sharing failure and keeps the original error', async () => {
  const directory = root();
  engine(directory);
  const { invoke } = setup();
  const original = Object.assign(new Error('fixture disk full'), { code: 'ENOSPC' });
  const attempted = vi.spyOn(fs, 'renameSync').mockImplementation(() => {
    throw original;
  });
  await expect(invoke('host', directory, bounds)).rejects.toBe(original);
  expect(attempted).toHaveBeenCalledTimes(1);
  expect(fs.readdirSync(base(directory)).some((name) => name.endsWith('.tmp'))).toBe(false);
});

it('does not issue a late hide after its shutdown request when a window closes', async () => {
  const directory = root();
  engine(directory);
  const { invoke, windows } = setup();
  const response = invoke('host', directory, bounds);
  ack(directory);
  await vi.advanceTimersByTimeAsync(50);
  await response;
  mock.events.get('before-quit')?.({ defaultPrevented: false });
  await vi.advanceTimersByTimeAsync(0);
  const beforeClose = read(path.join(base(directory), 'host.json'));
  windows[0].callbacks.get('closed')?.();
  expect(read(path.join(base(directory), 'host.json'))).toEqual(beforeClose);
  expect(mock.shutdown).toHaveBeenCalledExactlyOnceWith(
    { directory, engine: expect.objectContaining({ pid: 4242 }) },
    true
  );
});

it('awaits confirmed shared shutdown and ignores later panel/window hides', async () => {
  const directory = root();
  const shared = sharedEngine([directory]);
  const { invoke, windows, lifecycle } = setup();
  const initial = invoke('host', directory, bounds);
  ack(directory);
  await vi.advanceTimersByTimeAsync(50);
  await initial;
  let resolveShutdown!: () => void;
  mock.shutdown.mockImplementationOnce(
    () =>
      new Promise<void>((resolve) => {
        resolveShutdown = resolve;
      })
  );
  let finished = false;
  const first = lifecycle.prepareQuit();
  expect(lifecycle.prepareQuit()).toBe(first);
  const completed = first.then(() => {
    finished = true;
  });
  await vi.advanceTimersByTimeAsync(0);
  expect(finished).toBe(false);
  const control = read(path.join(shared.runtime_base, 'control.json'));
  expect(await invoke('host', directory, null)).toEqual({ ok: true });
  windows[0].callbacks.get('closed')?.();
  expect(read(path.join(shared.runtime_base, 'control.json'))).toEqual(control);
  expect(() => invoke('open', directory)).toThrow('正在退出');
  expect(() => invoke('command', directory, { action: 'fit' })).toThrow('正在退出');
  resolveShutdown();
  await completed;
  expect(finished).toBe(true);
  expect(mock.shutdown).toHaveBeenCalledOnce();
  expect(execFile).not.toHaveBeenCalled();
  expect(spawn).not.toHaveBeenCalled();
});

it('invalidates an older hide retry before confirmed shutdown begins', async () => {
  const directory = root();
  const shared = sharedEngine([directory]);
  const { invoke, lifecycle } = setup();
  const initial = invoke('host', directory, bounds);
  ack(directory);
  await vi.advanceTimersByTimeAsync(50);
  await initial;
  const target = path.join(shared.runtime_base, 'control.json');
  const original = read(target);
  const rename = fs.renameSync.bind(fs);
  vi.spyOn(fs, 'renameSync').mockImplementation((source, destination) => {
    const request = read(String(source));
    if (destination === target && request.visible === false && !request.quit)
      throw Object.assign(new Error('Delayed old hide'), { code: 'EBUSY' });
    rename(source, destination);
  });
  const oldHide = invoke('host', directory, null);
  await vi.advanceTimersByTimeAsync(0);
  await lifecycle.prepareQuit();
  await vi.advanceTimersByTimeAsync(500);
  await oldHide;
  expect(read(target)).toEqual(original);
  expect(mock.shutdown).toHaveBeenCalledExactlyOnceWith(
    { directory, engine: expect.objectContaining({ runtime_id: shared.runtime_id }) },
    true
  );
  expect(fs.readdirSync(shared.runtime_base).some((name) => name.endsWith('.tmp'))).toBe(false);
});

it('limits confirmed shutdown to managed providers without signalling unrelated processes', async () => {
  const managed = root();
  const unrelated = root();
  engine(managed);
  engine(unrelated);
  const { invoke, lifecycle } = setup();
  await invoke('open', managed);
  await lifecycle.prepareQuit();
  expect(mock.shutdown).toHaveBeenCalledExactlyOnceWith(
    { directory: managed, engine: expect.objectContaining({ pid: 4242 }) },
    true
  );
  expect(fs.existsSync(path.join(base(unrelated), 'host.json'))).toBe(false);
  expect(vi.mocked(process.kill).mock.calls.every((call) => call[1] === 0)).toBe(true);
  expect(execFile).not.toHaveBeenCalled();
  expect(spawn).not.toHaveBeenCalled();
});

it('preserves providers and source on shutdown failure and permits an explicit discard retry', async () => {
  const directory = root();
  sharedEngine([directory]);
  const source = path.join(directory, 'models/original.step');
  fs.mkdirSync(path.dirname(source), { recursive: true });
  fs.writeFileSync(source, 'original source fixture');
  const { invoke, lifecycle } = setup();
  await invoke('open', directory);
  const original = new Error('Persistent native control lock');
  mock.shutdown.mockRejectedValueOnce(original);
  await expect(lifecycle.prepareQuit()).rejects.toMatchObject({ errors: [original] });
  expect(fs.readFileSync(source, 'utf8')).toBe('original source fixture');
  expect(vi.mocked(process.kill).mock.calls.every((call) => call[1] === 0)).toBe(true);
  await expect(lifecycle.prepareQuit({ save: false })).resolves.toBeUndefined();
  expect(mock.shutdown).toHaveBeenNthCalledWith(
    2,
    { directory, engine: expect.objectContaining({ pid: 4242 }) },
    false
  );
  expect(fs.readFileSync(source, 'utf8')).toBe('original source fixture');
  expect(execFile).not.toHaveBeenCalled();
  expect(spawn).not.toHaveBeenCalled();
});

it('publishes only workspace receipts matching the active native context', async () => {
  const directory = root();
  sharedEngine([directory]);
  const { invoke } = setup();
  const receipt = {
    mode: 'post',
    available: true,
    revision: 4,
    directory,
    runtime_id: 'runtime-1',
    pid: 4242,
  };
  write(path.join(base(directory), 'workspace-state.json'), receipt);
  expect((await invoke('state', directory)).workspace).toEqual(receipt);
  write(path.join(base(directory), 'workspace-state.json'), { ...receipt, runtime_id: 'retired' });
  expect((await invoke('state', directory)).workspace).toBeNull();
  write(path.join(base(directory), 'workspace-state.json'), {
    ...receipt,
    directory: directory + '-different',
  });
  expect((await invoke('state', directory)).workspace).toBeNull();
});

it('validates and records workspace navigation before queuing the native command', async () => {
  const directory = root();
  sharedEngine([directory]);
  const { invoke } = setup();
  const request_id = 'aa123456-1234-1234-1234-123456789012';
  await invoke('command', directory, { action: 'workspace_mode', mode: 'post', request_id });
  expect(read(path.join(base(directory), 'engineering-navigation.json'))).toEqual({
    request_id,
    directory,
    runtime_id: 'runtime-1',
    pid: 4242,
  });
  const files = fs.readdirSync(path.join(base(directory), 'commands'));
  expect(files).toHaveLength(1);
  expect(read(path.join(base(directory), 'commands', files[0]))).toEqual({
    action: 'workspace_mode',
    mode: 'post',
    request_id,
  });
  expect(() =>
    invoke('command', directory, { action: 'workspace_mode', mode: 'unknown', request_id })
  ).toThrow('切换请求');
  expect(() =>
    invoke('command', directory, {
      action: 'workspace_mode',
      mode: 'pre',
      request_id: '../../escape',
    })
  ).toThrow('切换请求');
});

function engineeringRequest(directory: string, overrides: Record<string, unknown> = {}) {
  const request_id = 'a'.repeat(32);
  write(path.join(base(directory), 'engineering-requests', request_id + '.json'), {
    schema: 'particraft-engineering-request/v1',
    request_id,
    action: { type: 'show_result', job_id: 'job-real' },
    node_id: 'result-real',
    directory,
    runtime_id: 'runtime-1',
    pid: 4242,
    created_at: 1,
    status: 'pending',
    ...overrides,
  });
  return request_id;
}

it.each(['show_result', 'read_result_original'])(
  'prepares %s once without blocking polling or exposing model credentials',
  async (type) => {
    const directory = root();
    sharedEngine([directory]);
    const id = engineeringRequest(directory, { action: { type, job_id: 'job-real' } });
    const ensureSolver = vi.fn().mockResolvedValue(undefined);
    const end = vi.fn();
    vi.mocked(execFile).mockImplementation((...args: unknown[]) => {
      const callback = args[3] as (error: Error | null, stdout: string, stderr: string) => void;
      write(path.join(base(directory), 'engineering-request-results', id + '.json'), {
        status: 'completed',
      });
      callback(null, '{}', '');
      return { stdin: { on: vi.fn(), end } } as unknown as ReturnType<typeof execFile>;
    });
    vi.stubEnv('OPENAI_API_KEY', 'test-model-secret');
    vi.stubEnv('SOLVER_API_URL', 'http://127.0.0.1:19888');
    vi.stubEnv('SOLVER_API_KEY', 'test-service-key');
    const { invoke } = setup(ensureSolver);
    expect(await invoke('state', directory)).toHaveProperty('ok');
    await invoke('state', directory);
    await vi.advanceTimersByTimeAsync(0);
    expect(ensureSolver).toHaveBeenCalledTimes(1);
    expect(execFile).toHaveBeenCalledTimes(1);
    const options = vi.mocked(execFile).mock.calls[0][2] as {
      env: Record<string, string>;
      windowsHide: boolean;
      timeout: number;
    };
    expect(options).toMatchObject({ windowsHide: true, timeout: 90000 });
    expect(options.env.SOLVER_API_KEY).toBe('test-service-key');
    expect(options.env.TIANIX_DATA_DIR).toBe(mock.dataRoot ?? path.resolve(mock.runtimeRoot, '../data'));
    expect(options.env.OPENAI_API_KEY).toBeUndefined();
    expect(JSON.parse(end.mock.calls[0][0].toString('utf8'))).toEqual({
      directory,
      method: 'engineering_action',
      args: { request_id: id },
    });
    await invoke('state', directory);
    await vi.advanceTimersByTimeAsync(0);
    expect(execFile).toHaveBeenCalledTimes(1);
    vi.unstubAllEnvs();
  }
);

it('does not restart an expired native original read after its waiter cancels', async () => {
  const directory = root();
  sharedEngine([directory]);
  const id = engineeringRequest(directory, {
    action: { type: 'read_result_original', job_id: 'job-real' },
  });
  write(path.join(base(directory), 'engineering-request-results', id + '.cancel.json'), {
    request_id: id,
    cancelled: true,
  });
  const ensureSolver = vi.fn().mockResolvedValue(undefined);
  const { invoke } = setup(ensureSolver);
  await invoke('state', directory);
  await vi.advanceTimersByTimeAsync(0);
  expect(ensureSolver).not.toHaveBeenCalled();
  expect(execFile).not.toHaveBeenCalled();
  expect(fs.existsSync(path.join(base(directory), 'commands'))).toBe(false);
});

it('does not dispatch stale or already acknowledged engineering requests', async () => {
  const directory = root();
  sharedEngine([directory]);
  const id = engineeringRequest(directory, { pid: 999 });
  const { invoke } = setup();
  await invoke('state', directory);
  await vi.advanceTimersByTimeAsync(0);
  expect(execFile).not.toHaveBeenCalled();
  engineeringRequest(directory);
  write(path.join(base(directory), 'engineering-request-results', id + '.json'), {
    status: 'failed',
  });
  await invoke('state', directory);
  await vi.advanceTimersByTimeAsync(0);
  expect(execFile).not.toHaveBeenCalled();
});

it('rechecks active context after solver startup before opening an old tree request', async () => {
  const first = root();
  const second = root();
  const physical = sharedEngine([first, second]);
  engineeringRequest(first);
  let ready!: () => void;
  const ensure = () =>
    new Promise<void>((accept) => {
      ready = accept;
    });
  const { invoke } = setup(ensure);
  await invoke('state', first);
  write(path.join(physical.runtime_base, 'engine.json'), { ...physical, active_directory: second });
  ready();
  await vi.advanceTimersByTimeAsync(0);
  expect(execFile).not.toHaveBeenCalled();
});

it('refreshes registered jobs asynchronously while pending and stops polling terminal history', async () => {
  const directory = root();
  engine(directory);
  const registryPath = path.join(directory, '.solver-integration/state.json');
  const summaryPath = path.join(directory, '.particraft/engineering/status-refresh.json');
  write(registryPath, { jobs: { 'job-one': { status: 'queued' } } });
  let terminal = false;
  let method = '';
  vi.mocked(execFile).mockImplementation((...args: unknown[]) => {
    const callback = args[3] as (error: Error | null, stdout: string, stderr: string) => void;
    return {
      stdin: {
        on: vi.fn(),
        end: (input: Buffer) => {
          method = JSON.parse(input.toString('utf8')).method;
          const jobs = Object.keys(read(registryPath).jobs).sort();
          write(summaryPath, {
            checked_at: Date.now() / 1000,
            pending_count: terminal ? 0 : 1,
            registry_jobs: jobs,
          });
          callback(null, '{}', '');
        },
      },
    } as unknown as ReturnType<typeof execFile>;
  });
  const { invoke } = setup();
  expect(await invoke('state', directory)).toHaveProperty('ok');
  await invoke('state', directory);
  await vi.advanceTimersByTimeAsync(0);
  expect(method).toBe('engineering_refresh');
  expect(execFile).toHaveBeenCalledTimes(1);
  await invoke('state', directory);
  await vi.advanceTimersByTimeAsync(0);
  expect(execFile).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(3100);
  terminal = true;
  await invoke('state', directory);
  await vi.advanceTimersByTimeAsync(0);
  expect(execFile).toHaveBeenCalledTimes(2);
  await vi.advanceTimersByTimeAsync(6000);
  await invoke('state', directory);
  await vi.advanceTimersByTimeAsync(0);
  expect(execFile).toHaveBeenCalledTimes(2);
  write(registryPath, {
    jobs: { 'job-one': { status: 'succeeded' }, 'job-two': { status: 'queued' } },
  });
  await invoke('state', directory);
  await vi.advanceTimersByTimeAsync(0);
  expect(execFile).toHaveBeenCalledTimes(3);
});

it('does not synchronously parse full CAD publications or repeatedly transfer unchanged trees', async () => {
  const directory = root();
  engine(directory);
  write(path.join(directory, '.particraft/geometry/current.json'), {
    provider: 'native',
    task_id: taskId,
  });
  const document = {
    provider: 'native',
    revision: 9,
    label: 'Robot',
    documents: [
      {
        name: 'Assembly',
        features: Array.from({ length: 1401 }, (_, index) => ({ name: `Part${index}` })),
      },
    ],
  };
  write(path.join(base(directory), 'document.json'), document);
  write(path.join(base(directory), 'tasks', `${taskId}.json`), {
    task_id: taskId,
    title: 'Import robot',
    status: 'running',
    checkpoints: [{ revision: 9, label: 'Loaded', time: 5, documents: document.documents }],
    stdout: 'Large text'.repeat(10000),
  });
  const { invoke } = setup();
  const syncRead = vi.spyOn(fs, 'readFileSync');
  const first = await invoke('state', directory);
  expect(first.document).toEqual(document);
  expect(first.task.checkpoints).toEqual([{ revision: 9, label: 'Loaded', time: 5 }]);
  expect(first.task.stdout).toBeUndefined();
  expect(
    syncRead.mock.calls.some(
      ([file]) =>
        String(file).endsWith('document.json') ||
        String(file).includes(`${path.sep}tasks${path.sep}`)
    )
  ).toBe(false);
  const again = await invoke('state', directory, first.publication);
  expect(again.unchanged).toBe(true);
  expect(again.document).toBeNull();
  expect(JSON.stringify(again).length).toBeLessThan(1000);
  write(path.join(base(directory), 'tasks', `${taskId}.json`), {
    task_id: taskId,
    title: 'Import robot',
    status: 'completed',
    checkpoints: [],
  });
  const completed = await invoke('state', directory, first.publication);
  expect(completed.task.status).toBe('completed');
  expect(completed.document).toBeNull();
  expect(completed.retained_fields).toContain('document');
});

it('rejects an asynchronous state response after its renderer loses authorization', async () => {
  const directory = root();
  engine(directory);
  const { invoke, authorize } = setup();
  const response = invoke('state', directory);
  authorize.mockImplementation(() => {
    throw new Error('Untrusted renderer');
  });
  await expect(response).rejects.toThrow('Untrusted');
});

it('does not return an old queued task under a new current task after asynchronous reads', async () => {
  const directory = root();
  engine(directory);
  const { invoke } = setup();
  const response = invoke('state', directory);
  write(path.join(directory, '.particraft/geometry/current.json'), {
    provider: 'native',
    task_id: taskId,
  });
  await expect(response).rejects.toThrow('任务已更新');
});

it('only publishes hidden task-window state for its exact active native task and runtime', async () => {
  const directory = root();
  const physical = sharedEngine([directory]);
  write(path.join(directory, '.particraft/geometry/current.json'), {
    provider: 'native',
    task_id: taskId,
  });
  write(path.join(base(directory), 'tasks', `${taskId}.json`), {
    task_id: taskId,
    status: 'running',
  });
  const marker = {
    active: true,
    hidden: true,
    directory,
    task_id: taskId,
    runtime_id: physical.runtime_id,
    pid: physical.pid,
  };
  write(path.join(base(directory), 'task-window-state.json'), marker);
  const { invoke } = setup();
  expect((await invoke('state', directory)).task_window).toEqual(marker);
  write(path.join(base(directory), 'task-window-state.json'), {
    ...marker,
    runtime_id: 'old-runtime',
  });
  expect((await invoke('state', directory)).task_window).toBeNull();
  write(path.join(base(directory), 'task-window-state.json'), {
    ...marker,
    task_id: 'cad-' + 'b'.repeat(32),
  });
  expect((await invoke('state', directory)).task_window).toBeNull();
});

it('accepts a proven prehidden busy window after persisting hide without waiting for its blocked GUI', async () => {
  const directory = root();
  const physical = sharedEngine([directory]);
  const { invoke } = setup();
  const initial = invoke('host', directory, bounds);
  ack(directory);
  await vi.advanceTimersByTimeAsync(50);
  expect((await initial).ok).toBe(true);
  write(path.join(directory, '.particraft/geometry/current.json'), {
    provider: 'native',
    task_id: taskId,
  });
  write(path.join(base(directory), 'task-window-state.json'), {
    active: true,
    hidden: true,
    directory,
    task_id: taskId,
    runtime_id: physical.runtime_id,
    pid: physical.pid,
  });
  expect(await invoke('host', directory, null)).toEqual({ ok: true });
  expect(read(path.join(base(directory), 'host.json')).visible).toBe(false);
  expect(read(path.join(physical.runtime_base, 'control.json'))).toMatchObject({
    directory,
    visible: false,
  });
});

it.each([
  { active: false },
  { hidden: false },
  { directory: 'another-project' },
  { runtime_id: 'another-runtime' },
  { pid: 999 },
  { task_id: 'cad-' + 'b'.repeat(32) },
])('never skips native hide acknowledgement for a mismatched busy marker: %j', async (wrong) => {
  const directory = root();
  const physical = sharedEngine([directory]);
  const { invoke } = setup();
  const initial = invoke('host', directory, bounds);
  ack(directory);
  await vi.advanceTimersByTimeAsync(50);
  await initial;
  write(path.join(directory, '.particraft/geometry/current.json'), {
    provider: 'native',
    task_id: taskId,
  });
  write(path.join(base(directory), 'task-window-state.json'), {
    active: true,
    hidden: true,
    directory,
    task_id: taskId,
    runtime_id: physical.runtime_id,
    pid: physical.pid,
    ...wrong,
  });
  const response = invoke('host', directory, null);
  await vi.advanceTimersByTimeAsync(3100);
  expect((await response).ok).toBe(false);
});

it('merges compact live phase progress without rereading the unchanged large task snapshot', async () => {
  const directory = root();
  const physical = sharedEngine([directory]);
  write(path.join(directory, '.particraft/geometry/current.json'), {
    provider: 'native',
    task_id: taskId,
  });
  write(path.join(base(directory), 'tasks', `${taskId}.json`), {
    task_id: taskId,
    title: 'Import assembly',
    status: 'running',
    checkpoints: [],
    stdout: 'x'.repeat(300000),
  });
  write(path.join(base(directory), 'document.json'), { revision: 1, documents: [] });
  const progressPath = path.join(base(directory), 'progress', `${taskId}.json`);
  const progress = {
    task_id: taskId,
    pid: physical.pid,
    runtime_id: physical.runtime_id,
    directory,
    phase: {
      code: 'inspecting',
      label: 'Inspect assembly',
      current: 7,
      total: 1401,
      unit: 'objects',
    },
    started_at: 123,
  };
  write(progressPath, progress);
  const { invoke } = setup();
  const first = await invoke('state', directory);
  expect(first.task.phase).toEqual(progress.phase);
  expect(first.task.started_at).toBe(123);
  write(progressPath, { ...progress, phase: { ...progress.phase, current: 23 } });
  const next = await invoke('state', directory, first.publication);
  expect(next.task.phase.current).toBe(23);
  expect(next.retained_fields).toContain('document');
  expect(next.publication.version).not.toBe(first.publication.version);
  write(progressPath, {
    ...progress,
    runtime_id: 'old-runtime',
    phase: { ...progress.phase, current: 999 },
  });
  expect((await invoke('state', directory)).task.phase).toBeUndefined();
});

it('inventories this desktop background engines without requiring a visible panel and excludes foreign ownership', async () => {
  const owned = root();
  const foreign = root();
  const missingOwner = root();
  const owner = { instance: 'this-desktop-instance', pid: 9000 };
  for (const directory of [owned, foreign, missingOwner]) engine(directory);
  write(path.join(base(owned), 'engine.json'), {
    ...read(path.join(base(owned), 'engine.json')),
    desktop_owner: owner,
  });
  write(path.join(base(foreign), 'engine.json'), {
    ...read(path.join(base(foreign), 'engine.json')),
    desktop_owner: { ...owner, instance: 'another-desktop' },
  });
  const { lifecycle } = setup(undefined, {
    projectRoots: () => [owned, foreign, missingOwner],
    desktopOwner: owner,
  });
  expect(lifecycle.hasManagedEngines()).toBe(true);
  await lifecycle.prepareQuit({ save: false });
  expect(mock.shutdown).toHaveBeenCalledExactlyOnceWith(
    { directory: owned, engine: expect.objectContaining({ desktop_owner: owner }) },
    false
  );
  expect(fs.existsSync(path.join(base(foreign), 'host.json'))).toBe(false);
  expect(fs.existsSync(path.join(base(missingOwner), 'host.json'))).toBe(false);
});

it('authorizes cheap resource health reads without spawning Python or changing native windows', async () => {
  const directory = root();
  const { invoke } = setup();
  await expect(
    invoke('resourceHealth', directory, undefined, { windowId: 999 } as never)
  ).rejects.toThrow('Untrusted renderer');
  await expect(invoke('resourceHealth', path.join(directory, 'untrusted'))).rejects.toThrow();
  const health = await invoke('resourceHealth', directory);
  expect(health.memory.total_bytes).toBeGreaterThan(0);
  expect(health.disk.total_bytes).toBeGreaterThan(0);
  expect(mock.control).not.toHaveBeenCalled();
  expect(execFile).not.toHaveBeenCalled();
  expect(spawn).not.toHaveBeenCalled();
});

it('allows saved project roots for read-only resource counters before any conversation is open', async () => {
  const directory = path.join(root(), 'saved-project');
  fs.mkdirSync(directory);
  let allowed = [directory];
  const ensureSolver = vi.fn();
  const { invoke } = setup(ensureSolver, { resourceDirectories: () => allowed });
  const health = await invoke('resourceHealth', directory);
  expect(health.disk.total_bytes).toBeGreaterThan(0);
  await invoke('resources', directory);
  expect(mock.control).toHaveBeenCalledWith(directory, 'resource_status');
  expect(() => invoke('cancelTasks', directory, {})).toThrow('项目工作目录不可用');
  await expect(invoke('resourceHealth', path.join(directory, 'unlisted'))).rejects.toThrow();
  const pending = invoke('resourceHealth', directory);
  allowed = [];
  await expect(pending).rejects.toThrow('项目工作目录不可用');
  expect(ensureSolver).not.toHaveBeenCalled();
  expect(execFile).not.toHaveBeenCalled();
  expect(spawn).not.toHaveBeenCalled();
});


it('does not let a background desktop reclaim a native surface attached elsewhere', async () => {
  const directory = root();
  sharedEngine([directory]);
  const { invoke, windows, events } = setup();
  const first = invoke('host', directory, bounds);
  await vi.waitFor(() => expect(fs.existsSync(path.join(base(directory), 'host.json'))).toBe(true));
  ack(directory);
  await vi.advanceTimersByTimeAsync(60);
  expect(await first).toEqual({ ok: true });
  const ownedRequest = read(path.join(base(directory), 'host.json'));
  windows[1].isFocused.mockReturnValue(false);
  expect(await invoke('host', directory, bounds, events[1])).toMatchObject({
    ok: false, reason: { code: 'background_conversation' },
  });
  expect(read(path.join(base(directory), 'host.json'))).toEqual(ownedRequest);
  windows[1].isFocused.mockReturnValue(true);
  const transfer = invoke('host', directory, bounds, events[1]);
  await vi.waitFor(() => expect(read(path.join(base(directory), 'host.json')).parent).toBe('1002'));
  ack(directory);
  await vi.advanceTimersByTimeAsync(60);
  expect(await transfer).toEqual({ ok: true });
});
