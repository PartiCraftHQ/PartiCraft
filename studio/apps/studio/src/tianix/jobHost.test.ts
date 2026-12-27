import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { BrowserWindow, Event as ElectronEvent, MessageBoxOptions } from 'electron';
import type { JobService } from '../jobs/jobService';
import type { JobBackend, JobPage, JobQuery, JobRef, ManagedJob } from '../jobs/types';
import type { LocalTaskHost } from './localTaskHost';

const mock = vi.hoisted(() => ({
  choices: [0],
  menus: [] as unknown[],
  trays: [] as { callbacks: Record<string, () => void> }[],
}));
vi.mock('electron', () => ({
  app: { quit: vi.fn() },
  ipcMain: { handle: vi.fn() },
  dialog: { showMessageBox: vi.fn() },
  Menu: {
    buildFromTemplate: (menu: unknown) => {
      mock.menus.push(menu);
      return menu;
    },
  },
  Tray: class {
    callbacks: Record<string, () => void> = {};
    constructor() {
      mock.trays.push(this);
    }
    on(event: string, callback: () => void) {
      this.callbacks[event] = callback;
    }
    setContextMenu = vi.fn();
    setToolTip = vi.fn();
    destroy = vi.fn();
  },
}));
import { app, dialog, ipcMain } from 'electron';
import { JobHost } from './jobHost';

const hosts: JobHost[] = [];
beforeEach(() => {
  mock.choices = [0];
  vi.mocked(app.quit).mockClear();
  mock.menus.length = 0;
  mock.trays.length = 0;
  vi.mocked(dialog.showMessageBox)
    .mockReset()
    .mockImplementation(async () => ({
      response: mock.choices.length > 1 ? mock.choices.shift()! : mock.choices[0],
      checkboxChecked: false,
    }));
});
afterEach(() => {
  hosts.splice(0).forEach((host) => host.stop());
  vi.useRealTimers();
  vi.restoreAllMocks();
});

function job(backend: JobBackend, index = 1): ManagedJob {
  return {
    backend,
    job_id: (backend === 'mpm' ? 'job-' : 'run-') + index.toString(16),
    workspace_id: 'workspace-' + index,
    title: '真实计算',
    status: 'running',
    created_at: '2026-10-15T10:00:00Z',
    solver_name: '计算服务',
  };
}
function page(jobs: ManagedJob[] = []): JobPage {
  return { jobs, active_count: jobs.length, total: jobs.length };
}
function shownDialog(index = 0): MessageBoxOptions {
  const arguments_: readonly unknown[] = vi.mocked(dialog.showMessageBox).mock.calls[index];
  return (arguments_.length > 1 ? arguments_[1] : arguments_[0]) as MessageBoxOptions;
}
type CloseEventFixture = Pick<ElectronEvent, 'preventDefault'>;
function windowFixture(id: number) {
  const callbacks: Record<string, (event: CloseEventFixture) => void> = {};
  return {
    id,
    callbacks,
    on: (event: string, callback: (event: CloseEventFixture) => void) => {
      callbacks[event] = callback;
    },
    hide: vi.fn(),
    show: vi.fn(),
    close: vi.fn(),
    isMinimized: () => false,
    isDestroyed: () => false,
    webContents: {
      send: vi.fn(),
      isDestroyed: () => false,
      mainFrame: { detached: false, isDestroyed: () => false, send: vi.fn() },
    },
  };
}
function setup(
  options: {
    active?: boolean;
    owned?: JobBackend[];
    windowCount?: number;
    localTasks?: Pick<LocalTaskHost, 'list' | 'cancel'>;
  } = {}
) {
  const owned = [...(options.owned ?? ['mpm', 'compute'])];
  const activeBackend = owned[0] ?? 'mpm';
  const service = {
    list: vi.fn(async (query: JobQuery = {}): Promise<JobPage> =>
      page(options.active === false || query.backend !== activeBackend ? [] : [job(activeBackend)])
    ),
    action: vi.fn(async (_ref: JobRef, _action: string, _payload: Record<string, unknown>) => ({})),
  };
  const windows = Array.from({ length: options.windowCount ?? 1 }, (_, i) => windowFixture(i + 1));
  const restore = vi.fn(async () => {});
  const host = new JobHost(
    service as unknown as JobService,
    () => windows[0] as unknown as BrowserWindow,
    () => windows as unknown as BrowserWindow[],
    restore,
    'icon.ico',
    () => owned,
    options.localTasks
  );
  windows.forEach((win) => host.attach(win as unknown as BrowserWindow));
  hosts.push(host);
  return {
    host,
    service,
    windows,
    win: windows[0],
    callbacks: windows[0].callbacks,
    restore,
    owned,
  };
}

function jobIpc(channel: string) {
  const listener = vi.mocked(ipcMain.handle).mock.calls.find(([name]) => name === channel)![1];
  return (...args: unknown[]) => listener({} as never, ...args);
}

it('blocks starts throughout the update probe and shutdown, then admits work after abort', async () => {
  vi.mocked(ipcMain.handle).mockClear();
  const { host, service } = setup({ active: false });
  const action = jobIpc('jobs:action');
  const python = jobIpc('jobs:python');
  const ref = job('mpm');
  const decision = host.allowQuit(true);
  const retry = action(ref, 'retry', {});
  const submit = action(ref, 'submit', {});
  const dispatch = python({ action: 'dispatch' });
  await expect(retry).rejects.toThrow('正在退出');
  await expect(submit).rejects.toThrow('正在退出');
  await expect(dispatch).rejects.toThrow('正在退出');
  await expect(decision).resolves.toBe(true);
  await expect(action(ref, 'resume', {})).rejects.toThrow('正在退出');
  await expect(action(ref, 'retry', {})).rejects.toThrow('正在退出');
  expect(service.action).not.toHaveBeenCalled();
  await action(ref, 'cancel', {});
  expect(service.action).toHaveBeenCalledExactlyOnceWith(ref, 'cancel', {});
  host.resumeAfterAbortedQuit();
  await action(ref, 'retry', {});
  expect(service.action).toHaveBeenLastCalledWith(ref, 'retry', {});
});

it('unlocks after a busy update probe and refuses to drain across an in-flight retry', async () => {
  vi.mocked(ipcMain.handle).mockClear();
  const { host, service } = setup();
  const action = jobIpc('jobs:action');
  await expect(host.allowQuit(true)).resolves.toBe(false);
  service.list.mockResolvedValue(page());
  const retry = action(job('mpm'), 'retry', {});
  await expect(host.allowQuit(true)).resolves.toBe(false);
  await retry;
  expect(service.action).toHaveBeenCalledOnce();
  await expect(host.allowQuit(true)).resolves.toBe(true);
});

it('keeps monitoring and other windows alive when a renderer frame is disposed, then resumes delivery', async () => {
  const { host, windows } = setup({ windowCount: 2 });
  const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
  const broken = windows[0].webContents.mainFrame.send;
  broken.mockImplementation(() => {
    throw new Error('Render frame was disposed');
  });
  await host.monitor.refresh();
  await host.monitor.refresh();
  expect(host.monitor.state.connected).toBe(true);
  expect(windows[1].webContents.mainFrame.send).toHaveBeenCalledTimes(2);
  expect(warn).toHaveBeenCalledTimes(1);
  broken.mockImplementation(() => {});
  await host.monitor.refresh();
  expect(broken).toHaveBeenCalledTimes(3);
  broken.mockImplementation(() => {
    throw new Error('New renderer failure');
  });
  await host.monitor.refresh();
  expect(warn).toHaveBeenCalledTimes(2);
});

it('skips destroyed recipients and resumes on a live frame even if Electron retains its detached flag', async () => {
  const { host, windows } = setup({ windowCount: 3 });
  windows[0].webContents.isDestroyed = () => true;
  windows[1].webContents.mainFrame.isDestroyed = () => true;
  await host.monitor.refresh();
  expect(windows[0].webContents.mainFrame.send).not.toHaveBeenCalled();
  expect(windows[1].webContents.mainFrame.send).not.toHaveBeenCalled();
  expect(windows[2].webContents.mainFrame.send).toHaveBeenCalledOnce();
  windows[1].webContents.mainFrame.isDestroyed = () => false;
  windows[1].webContents.mainFrame.detached = true;
  await host.monitor.refresh();
  expect(windows[1].webContents.mainFrame.send).toHaveBeenCalledOnce();
});

it('title-bar close requests the unified quit flow without hiding or cancelling owned work', async () => {
  const { service, callbacks, win } = setup({ owned: ['compute'] });
  const preventDefault = vi.fn();
  callbacks.close({ preventDefault });
  expect(app.quit).toHaveBeenCalledOnce();
  expect(preventDefault).toHaveBeenCalledOnce();
  expect(win.hide).not.toHaveBeenCalled();
  expect(service.list).not.toHaveBeenCalled();
  expect(service.action).not.toHaveBeenCalled();
  expect(mock.trays).toHaveLength(0);
});

it('idle close quits; returning from the running-work confirmation keeps everything', async () => {
  const idle = setup({ active: false, owned: ['compute'] });
  idle.callbacks.close({ preventDefault: vi.fn() });
  expect(app.quit).toHaveBeenCalledOnce();
  expect(idle.win.hide).not.toHaveBeenCalled();
  expect(await idle.host.allowQuit()).toBe(true);
  expect(dialog.showMessageBox).not.toHaveBeenCalled();
  const busy = setup({ owned: ['compute'] });
  mock.choices = [1];
  expect(await busy.host.allowQuit()).toBe(false);
  expect(busy.win.hide).not.toHaveBeenCalled();
  expect(busy.service.action).not.toHaveBeenCalled();
});

it('quit with running work offers only stop-and-exit or return, never background running', async () => {
  const { host, service, win } = setup({ owned: ['compute'] });
  const stop = vi.spyOn(host, 'stop');
  mock.choices = [0];
  expect(await host.allowQuit()).toBe(true);
  const options = shownDialog();
  expect(options.buttons).toEqual(['停止并退出', '返回软件']);
  expect(options.cancelId).toBe(1);
  expect(service.action).toHaveBeenCalledWith(job('compute'), 'cancel', {});
  expect(stop).toHaveBeenCalledOnce();
  expect(win.hide).not.toHaveBeenCalled();
  expect(mock.trays).toHaveLength(0);
});

it('a preprocessing-only host with no owned solver closes and quits without probing offline services', async () => {
  const { host, service, callbacks, win } = setup({ owned: [] });
  service.list.mockRejectedValue(new Error('offline external MPM'));
  host.monitor.state = { active_count: 99, connected: false, completed: [] };
  callbacks.close({ preventDefault: vi.fn() });
  expect(app.quit).toHaveBeenCalledOnce();
  expect(win.close).not.toHaveBeenCalled();
  expect(await host.allowQuit()).toBe(true);
  expect(service.list).not.toHaveBeenCalled();
  expect(service.action).not.toHaveBeenCalled();
  expect(dialog.showMessageBox).not.toHaveBeenCalled();
  expect(win.hide).not.toHaveBeenCalled();
});

it('closing a secondary chat leaves its siblings and shared services running', () => {
  const { service, callbacks, windows } = setup({ windowCount: 2 });
  service.list.mockRejectedValue(new Error('offline'));
  const preventDefault = vi.fn();
  callbacks.close({ preventDefault });
  expect(preventDefault).not.toHaveBeenCalled();
  expect(app.quit).not.toHaveBeenCalled();
  expect(service.list).not.toHaveBeenCalled();
  expect(service.action).not.toHaveBeenCalled();
  windows.forEach((win) => {
    expect(win.close).not.toHaveBeenCalled();
    expect(win.hide).not.toHaveBeenCalled();
  });
  expect(dialog.showMessageBox).not.toHaveBeenCalled();
});

it('closing a busy secondary window stops only its own local tasks after confirmation', async () => {
  const tasks = [{ root: 'project', task_id: 'owned', title: 'Mesh', status: 'running' }];
  const localTasks = { list: vi.fn(async () => tasks), cancel: vi.fn(async () => {}) };
  const { windows } = setup({ windowCount: 2, localTasks });
  const preventDefault = vi.fn();
  windows[1].callbacks.close({ preventDefault });
  await vi.waitFor(() => expect(windows[1].close).toHaveBeenCalledOnce());
  expect(preventDefault).toHaveBeenCalledOnce();
  expect(localTasks.list).toHaveBeenCalledWith(2);
  expect(localTasks.cancel).toHaveBeenCalledWith(tasks);
  expect(app.quit).not.toHaveBeenCalled();
  expect(windows[0].close).not.toHaveBeenCalled();
});

it('an unowned external backend is neither queried nor cancelled when owned compute is idle', async () => {
  const { host, service } = setup({ owned: ['compute'], active: false });
  service.list.mockImplementation(async (query = {}) => {
    if (query.backend !== 'compute') throw new Error('unowned upstream must not be queried');
    return page();
  });
  expect(await host.allowQuit()).toBe(true);
  expect(service.list).toHaveBeenCalled();
  expect(service.list.mock.calls.every(([query]) => query?.backend === 'compute')).toBe(true);
  expect(service.action).not.toHaveBeenCalled();
  expect(dialog.showMessageBox).not.toHaveBeenCalled();
});

it('a failed probe whose owned process has actually exited permits quit without a false warning', async () => {
  const { host, service, owned } = setup({ owned: ['compute'] });
  service.list.mockImplementation(async () => {
    owned.length = 0;
    throw new Error('owned child exited during probe');
  });
  expect(await host.allowQuit()).toBe(true);
  expect(dialog.showMessageBox).not.toHaveBeenCalled();
  expect(service.action).not.toHaveBeenCalled();
});

it('ownership is checked again after the dialog so departed services are never cancelled', async () => {
  const { host, service, owned } = setup({ owned: ['compute'] });
  vi.mocked(dialog.showMessageBox).mockImplementationOnce(async () => {
    owned.length = 0;
    return { response: 0, checkboxChecked: false };
  });
  expect(await host.allowQuit()).toBe(true);
  expect(service.action).not.toHaveBeenCalled();
});

it('retries an incomplete 503 response and only exits after a confirmed idle result', async () => {
  const { host, service } = setup({ owned: ['compute'] });
  host.monitor.state.active_count = 1;
  service.list.mockResolvedValueOnce({ ...page(), complete: false }).mockResolvedValueOnce(page());
  mock.choices = [0, 2];
  expect(await host.allowQuit()).toBe(true);
  expect(service.list).toHaveBeenCalledTimes(2);
  expect(shownDialog()).toMatchObject({
    message: expect.stringContaining('1'),
    buttons: ['重试', '停止并退出', '返回软件'], defaultId: 2, cancelId: 2,
  });
});

it('requires explicit stop when the owned service cannot be queried', async () => {
  const { host, service } = setup({ owned: ['compute'] });
  const stop = vi.spyOn(host, 'stop');
  service.list.mockRejectedValue(new Error('ETIMEDOUT'));
  mock.choices = [2, 1];
  expect(await host.allowQuit()).toBe(false);
  expect(stop).not.toHaveBeenCalled();
  expect(await host.allowQuit()).toBe(true);
  expect(stop).toHaveBeenCalledOnce();
  expect(service.action).not.toHaveBeenCalled();
});

it.each([
  { name: 'missing active count', patch: { active_count: undefined } },
  { name: 'NaN active count', patch: { active_count: Number.NaN } },
  { name: 'invalid jobs array', patch: { jobs: null } },
  { name: 'incomplete page', patch: { complete: false } },
])('$name keeps the window on return', async ({ patch }) => {
  const { host, service } = setup({ owned: ['compute'] });
  service.list.mockResolvedValue({ ...page(), ...patch } as unknown as JobPage);
  mock.choices = [2];
  expect(await host.allowQuit()).toBe(false);
});

it('includes confirmed active work when another backend fails', async () => {
  const { host, service } = setup();
  service.list.mockImplementation(async (query = {}) => {
    if (query.backend === 'mpm') throw new Error('upstream disconnected');
    return page([job('compute'), job('compute', 2)]);
  });
  mock.choices = [2, 1];
  expect(await host.allowQuit()).toBe(false);
  expect(shownDialog().message).toContain('2');
  expect(await host.allowQuit()).toBe(true);
});

it('asks after four seconds even if the service never answers', async () => {
  vi.useFakeTimers();
  const { host, service } = setup({ owned: ['compute'] });
  service.list.mockImplementation(() => new Promise<JobPage>(() => {}));
  mock.choices = [2];
  const decision = host.allowQuit();
  await vi.advanceTimersByTimeAsync(4100);
  expect(await decision).toBe(false);
  expect(shownDialog().cancelId).toBe(2);
});

it('concurrent quit requests share one dialog and do not repeat cancellation', async () => {
  const { host, service } = setup({ owned: ['compute'] });
  let finish!: (answer: { response: number; checkboxChecked: boolean }) => void;
  vi.mocked(dialog.showMessageBox).mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        finish = resolve;
      })
  );
  const first = host.allowQuit();
  const second = host.allowQuit();
  await vi.waitFor(() => expect(dialog.showMessageBox).toHaveBeenCalledOnce());
  expect(await second).toBe(false);
  finish({ response: 1, checkboxChecked: false });
  expect(await first).toBe(false);
  expect(service.action).not.toHaveBeenCalled();
});

it('cancellation is requested for every owned job across pages before stopping', async () => {
  const { host, service } = setup();
  const records = {
    mpm: [job('mpm')],
    compute: Array.from({ length: 103 }, (_, i) => job('compute', i + 1)),
  };
  const key = (ref: JobRef) => ref.backend + ':' + ref.job_id;
  service.list.mockImplementation(async (query = {}) => {
    if (!query.backend) throw new Error('backend-specific ownership required');
    const active = records[query.backend];
    return {
      jobs: active.slice(query.offset ?? 0, (query.offset ?? 0) + (query.limit ?? 100)),
      active_count: active.length,
      total: active.length,
    };
  });
  mock.choices = [0];
  expect(await host.allowQuit()).toBe(true);
  expect(service.action).toHaveBeenCalledTimes(104);
  expect(new Set(service.action.mock.calls.map(([ref]) => key(ref))).size).toBe(104);
});

it('duplicate ownership records do not inflate active counts, queries or cancellations', async () => {
  const { host, service } = setup({ owned: ['compute', 'compute'] });
  mock.choices = [0];
  expect(await host.allowQuit()).toBe(true);
  expect(service.action).toHaveBeenCalledOnce();
  expect(service.list).toHaveBeenCalledOnce();
  expect(shownDialog().message).toContain('1');
});

it('a failed or unanswered cancellation does not keep the software running', async () => {
  vi.useFakeTimers();
  const failed = setup({ owned: ['compute'] });
  failed.service.action.mockRejectedValue(new Error('cancel operation failed'));
  mock.choices = [0];
  expect(await failed.host.allowQuit()).toBe(true);
  const silent = setup({ owned: ['compute'] });
  silent.service.action.mockImplementation(() => new Promise(() => {}));
  const decision = silent.host.allowQuit();
  await vi.advanceTimersByTimeAsync(5100);
  expect(await decision).toBe(true);
});

it('auto-restarts backend and retries jobs:list on transient fetch failed errors, or throws friendly Chinese error', async () => {
  const ensureReady = vi.fn(async () => {});
  const service = {
    list: vi
      .fn<() => Promise<JobPage>>()
      .mockRejectedValueOnce(new TypeError('fetch failed'))
      .mockResolvedValueOnce(page([job('mpm')])),
    detail: vi.fn(),
    action: vi.fn(),
  };
  vi.mocked(ipcMain.handle).mockClear();
  const win = windowFixture(99);
  const host = new JobHost(
    service as unknown as JobService,
    () => win as unknown as BrowserWindow,
    () => [win as unknown as BrowserWindow],
    vi.fn(async () => {}),
    'icon.ico',
    () => ['mpm', 'compute'],
    undefined,
    ensureReady,
    [0, 0]
  );
  hosts.push(host);

  const listHandler = vi
    .mocked(ipcMain.handle)
    .mock.calls.find(([channel]) => channel === 'jobs:list')?.[1];
  expect(listHandler).toBeTypeOf('function');

  const recovered = await listHandler!({} as never, {});
  expect(ensureReady).toHaveBeenCalledTimes(1);
  expect(service.list).toHaveBeenCalledTimes(2);
  expect(recovered.jobs).toHaveLength(1);

  service.list.mockRejectedValue(new TypeError('fetch failed'));
  await expect(listHandler!({} as never, {})).rejects.toThrow('本地计算服务正在重连或暂未就绪');
});

it('intercepts quit when owned backend only has paused jobs and allows opening succeeded job results', async () => {
  const pausedJob: ManagedJob = {
    ...job('mpm'),
    job_id: 'job-paused-hours',
    status: 'paused',
    sessionId: 'session-paused',
  };
  vi.mocked(ipcMain.handle).mockClear();
  const { host, service } = setup({ owned: ['mpm'] });
  service.list.mockResolvedValue({
    jobs: [pausedJob],
    active_count: 1,
    total: 1,
  });
  const stop = vi.spyOn(host, 'stop');

  // First attempt: user chooses "返回软件" -> must NOT stop owned solver service
  mock.choices = [1];
  expect(await host.allowQuit()).toBe(false);
  expect(dialog.showMessageBox).toHaveBeenCalledTimes(1);
  expect(shownDialog(0).message).toContain('1');
  expect(shownDialog(0).message).toContain('暂停');
  expect(service.action).not.toHaveBeenCalled();
  expect(stop).not.toHaveBeenCalled();

  // Second attempt: user confirms "停止并退出" -> cancels paused owned job and stops
  mock.choices = [0];
  expect(await host.allowQuit()).toBe(true);
  expect(service.action).toHaveBeenCalledWith(pausedJob, 'cancel', {});
  expect(stop).toHaveBeenCalledOnce();

  // Verify jobs:open accepts 'succeeded' terminal status on par with 'completed'
  vi.mocked(ipcMain.handle).mockClear();
  const detailService = {
    list: vi.fn(async () => page()),
    detail: vi.fn(async () => ({
      ...job('mpm'),
      status: 'succeeded',
      sessionId: 'session-ok',
      public_job: { solver: { id: 'mpm.unified.implicit' } },
    })),
    action: vi.fn(),
  };
  const win = windowFixture(101);
  const openHost = new JobHost(
    detailService as unknown as JobService,
    () => win as unknown as BrowserWindow,
    () => [win as unknown as BrowserWindow],
    vi.fn(async () => {}),
    'icon.ico',
    () => ['mpm']
  );
  hosts.push(openHost);
  const openHandler = vi
    .mocked(ipcMain.handle)
    .mock.calls.find(([channel]) => channel === 'jobs:open')?.[1];
  await expect(openHandler!({} as never, { backend: 'mpm', job_id: 'job-1' })).resolves.toEqual({
    sessionId: 'session-ok',
    backend: 'mpm',
    jobId: 'job-1',
    native: true,
  });
});

it('blocks update shutdown without cancellation on active or uncertain jobs', async () => {
  const { host, service } = setup();
  expect(await host.allowQuit(true)).toBe(false);
  service.list.mockRejectedValueOnce(new Error('offline'));
  expect(await host.allowQuit(true)).toBe(false);
  expect(service.action).not.toHaveBeenCalled();
  expect(dialog.showMessageBox).not.toHaveBeenCalled();
  service.list.mockResolvedValue(page());
  expect(await host.allowQuit(true)).toBe(true);
});
