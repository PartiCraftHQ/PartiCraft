import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { BrowserWindow, MessageBoxOptions } from 'electron';
import type { JobService } from '../jobs/jobService';
import type { JobBackend, JobPage, JobQuery, ManagedJob } from '../jobs/types';
import type { LocalTaskRef } from './localTaskHost';

const mock = vi.hoisted(() => ({ choices: [2], trays: [] as unknown[] }));
vi.mock('electron', () => ({
  app: { quit: vi.fn() },
  ipcMain: { handle: vi.fn() },
  dialog: { showMessageBox: vi.fn() },
  Menu: { buildFromTemplate: (value: unknown) => value },
  Tray: class {
    constructor() {
      mock.trays.push(this);
    }
    on = vi.fn();
    setContextMenu = vi.fn();
    setToolTip = vi.fn();
    destroy = vi.fn();
  },
}));
import { app, dialog } from 'electron';
import { JobHost } from './jobHost';
import { AgentServeLeaseRegistry } from '../agentServeLeaseRegistry';

const hosts: JobHost[] = [];
const localTask: LocalTaskRef = {
  root: 'F:/qa/本轮项目',
  task_id: 'python-owned-particles',
  title: '内部粒子生成',
  status: 'running',
};
const solverTask: ManagedJob = {
  backend: 'compute',
  job_id: 'run-owned',
  workspace_id: 'workspace-owned',
  title: '当前计算',
  status: 'running',
  created_at: '2026-10-15T10:00:00Z',
  solver_name: '计算服务',
};
const page = (jobs: ManagedJob[] = []): JobPage => ({
  jobs,
  total: jobs.length,
  active_count: jobs.length,
});

beforeEach(() => {
  mock.choices = [2];
  vi.mocked(app.quit).mockClear();
  mock.trays.length = 0;
  vi.mocked(dialog.showMessageBox)
    .mockReset()
    .mockImplementation(async () => ({
      response: mock.choices.length > 1 ? mock.choices.shift()! : mock.choices[0],
      checkboxChecked: false,
    }));
  vi.spyOn(console, 'warn').mockImplementation(() => {});
});
afterEach(() => {
  hosts.splice(0).forEach((host) => host.stop());
  vi.useRealTimers();
  vi.restoreAllMocks();
});

function windowFixture(id: number) {
  const callbacks: Record<string, (event: { preventDefault: () => void }) => void> = {};
  return {
    id,
    callbacks,
    on: (name: string, callback: (typeof callbacks)[string]) => {
      callbacks[name] = callback;
    },
    hide: vi.fn(),
    close: vi.fn(),
    show: vi.fn(),
    isDestroyed: () => false,
    isMinimized: () => false,
    webContents: { send: vi.fn() },
  };
}

function setup(options: { windows?: number; tasks?: LocalTaskRef[]; owned?: JobBackend[] } = {}) {
  const service = {
    list: vi.fn(async (_query?: JobQuery) => page()),
    action: vi.fn(async () => ({})),
  };
  const local = {
    list: vi.fn(async (_windowId?: number) => options.tasks ?? []),
    cancel: vi.fn(async (_tasks: LocalTaskRef[]) => {}),
  };
  const windows = Array.from({ length: options.windows ?? 1 }, (_, index) =>
    windowFixture(index + 1)
  );
  const host = new JobHost(
    service as unknown as JobService,
    () => windows[0] as unknown as BrowserWindow,
    () => windows as unknown as BrowserWindow[],
    async () => {},
    'icon.ico',
    () => options.owned ?? [],
    local
  );
  windows.forEach((window) => host.attach(window as unknown as BrowserWindow));
  hosts.push(host);
  return { host, service, local, windows, win: windows[0] };
}

it('a title-bar close with active local work requests a quit decision without hiding its Agent window', async () => {
  const { win, service, local } = setup({ tasks: [localTask] });
  const preventDefault = vi.fn();
  win.callbacks.close({ preventDefault });
  expect(app.quit).toHaveBeenCalledOnce();
  expect(preventDefault).toHaveBeenCalledOnce();
  expect(win.hide).not.toHaveBeenCalled();
  expect(local.list).not.toHaveBeenCalled();
  expect(local.cancel).not.toHaveBeenCalled();
  expect(service.list).not.toHaveBeenCalled();
  expect(win.close).not.toHaveBeenCalled();
});

it('an idle sibling closes independently and releases only its own Agent lease', async () => {
  const { win, windows, service, local } = setup({ windows: 2, owned: ['compute', 'mpm'] });
  const registry = new AgentServeLeaseRegistry({ info: vi.fn(), error: vi.fn() });
  const cleanupClosed = vi.fn(async () => {});
  const cleanupSibling = vi.fn(async () => {});
  const closedLease = registry.createExternal(
    'http://closed-agent',
    'closed-secret',
    cleanupClosed
  );
  const siblingLease = registry.createExternal(
    'http://sibling-agent',
    'sibling-secret',
    cleanupSibling
  );
  registry.attachWindow(1, closedLease);
  registry.attachWindow(2, siblingLease);
  // main.ts releases the closing window's lease from its closed listener.
  win.close.mockImplementation(() => {
    void registry.releaseWindow(win.id);
  });
  local.list.mockImplementation(async (windowId) => (windowId === 1 ? [] : [localTask]));
  const preventDefault = vi.fn();
  win.callbacks.close({ preventDefault });
  await vi.waitFor(() => expect(win.close).toHaveBeenCalledOnce());
  expect(preventDefault).toHaveBeenCalledOnce();
  expect(app.quit).not.toHaveBeenCalled();
  expect(local.list).toHaveBeenCalledExactlyOnceWith(1);
  expect(service.list).not.toHaveBeenCalled();
  expect(service.action).not.toHaveBeenCalled();
  expect(local.cancel).not.toHaveBeenCalled();
  expect(dialog.showMessageBox).not.toHaveBeenCalled();
  expect(cleanupClosed).toHaveBeenCalledOnce();
  expect(cleanupSibling).not.toHaveBeenCalled();
  expect(registry.get(1)).toBeNull();
  expect(registry.get(2)).toBe(siblingLease);
  expect(registry.getAcpUrl(2)).toBe('http://sibling-agent');
  expect(windows[1].close).not.toHaveBeenCalled();
  windows.forEach((window) => expect(window.hide).not.toHaveBeenCalled());
});

it('returning from a busy sibling close preserves both windows and their tasks', async () => {
  const { win, windows, service, local } = setup({
    windows: 2,
    tasks: [localTask],
    owned: ['compute'],
  });
  mock.choices = [1];
  const preventDefault = vi.fn();
  win.callbacks.close({ preventDefault });
  await vi.waitFor(() => expect(dialog.showMessageBox).toHaveBeenCalledOnce());
  const call: readonly unknown[] = vi.mocked(dialog.showMessageBox).mock.calls[0];
  const [owner, options] = call;
  expect(owner).toBe(win);
  expect((options as MessageBoxOptions).buttons).toEqual(['停止任务并关闭窗口', '返回窗口']);
  expect((options as MessageBoxOptions).cancelId).toBe(1);
  expect(preventDefault).toHaveBeenCalledOnce();
  expect(app.quit).not.toHaveBeenCalled();
  expect(local.list).toHaveBeenCalledExactlyOnceWith(1);
  expect(service.list).not.toHaveBeenCalled();
  expect(local.cancel).not.toHaveBeenCalled();
  windows.forEach((window) => {
    expect(window.hide).not.toHaveBeenCalled();
    expect(window.close).not.toHaveBeenCalled();
  });
});

it('confirming a busy sibling close cancels only that window work and leaves shared solver jobs alone', async () => {
  const { win, windows, service, local } = setup({ windows: 2, owned: ['compute'] });
  const otherTask = { ...localTask, task_id: 'other-window-task' };
  local.list.mockImplementation(async (windowId) => (windowId === 1 ? [localTask] : [otherTask]));
  mock.choices = [0];
  win.callbacks.close({ preventDefault: vi.fn() });
  await vi.waitFor(() => expect(win.close).toHaveBeenCalledOnce());
  expect(local.list).toHaveBeenCalledExactlyOnceWith(1);
  expect(local.cancel).toHaveBeenCalledExactlyOnceWith([localTask]);
  expect(windows[1].close).not.toHaveBeenCalled();
  expect(service.list).not.toHaveBeenCalled();
  expect(service.action).not.toHaveBeenCalled();
  expect(app.quit).not.toHaveBeenCalled();
  windows.forEach((window) => expect(window.hide).not.toHaveBeenCalled());
});

it('unknown sibling task state conservatively keeps both windows and permits a later retry', async () => {
  const { win, windows, local, service } = setup({ windows: 2 });
  local.list.mockRejectedValue(new Error('Python status transport is unavailable'));
  const preventDefault = vi.fn();
  win.callbacks.close({ preventDefault });
  await vi.waitFor(() =>
    expect(console.warn).toHaveBeenCalledWith(
      '无法确认窗口任务已停止，保留窗口供重试。',
      expect.any(Error)
    )
  );
  expect(preventDefault).toHaveBeenCalledOnce();
  expect(app.quit).not.toHaveBeenCalled();
  expect(local.list).toHaveBeenCalledExactlyOnceWith(1);
  windows.forEach((window) => {
    expect(window.hide).not.toHaveBeenCalled();
    expect(window.close).not.toHaveBeenCalled();
  });
  expect(local.cancel).not.toHaveBeenCalled();
  expect(service.list).not.toHaveBeenCalled();
  expect(service.action).not.toHaveBeenCalled();
  expect(dialog.showMessageBox).not.toHaveBeenCalled();
  local.list.mockResolvedValue([]);
  win.callbacks.close({ preventDefault: vi.fn() });
  await vi.waitFor(() => expect(win.close).toHaveBeenCalledOnce());
  expect(windows[1].close).not.toHaveBeenCalled();
  expect(app.quit).not.toHaveBeenCalled();
});

it('explicit quit counts owned solver work and local tasks and offers no background mode', async () => {
  const { host, local, service, win } = setup({ tasks: [localTask], owned: ['compute'] });
  service.list.mockResolvedValue(page([solverTask]));
  mock.choices = [1];
  expect(await host.allowQuit()).toBe(false);
  const options = vi.mocked(dialog.showMessageBox).mock.calls[0][0] as MessageBoxOptions;
  expect(options.message).toContain('2');
  expect(options.buttons).toEqual(['停止并退出', '返回软件']);
  expect(local.list).toHaveBeenCalledExactlyOnceWith(undefined);
  expect(local.cancel).not.toHaveBeenCalled();
  expect(service.action).not.toHaveBeenCalled();
  expect(win.hide).not.toHaveBeenCalled();
  expect(mock.trays).toHaveLength(0);
});

it('stop-and-exit cancels solver and local work, then stops every owned process', async () => {
  const { host, local, service } = setup({ tasks: [localTask], owned: ['compute'] });
  service.list.mockResolvedValue(page([solverTask]));
  mock.choices = [0];
  const stop = vi.spyOn(host, 'stop');
  expect(await host.allowQuit()).toBe(true);
  expect(service.action).toHaveBeenCalledWith(solverTask, 'cancel', {});
  expect(local.cancel).toHaveBeenCalledExactlyOnceWith([localTask]);
  expect(stop).toHaveBeenCalledOnce();
});

it('a failing or hanging local cancellation does not keep the software open', async () => {
  vi.useFakeTimers();
  const failing = setup({ tasks: [localTask] });
  failing.local.cancel.mockRejectedValue(new Error('urlopen WinError10061 internal_cancel_task'));
  mock.choices = [0];
  expect(await failing.host.allowQuit()).toBe(true);
  const hanging = setup({ tasks: [localTask] });
  hanging.local.cancel.mockImplementation(() => new Promise<void>(() => {}));
  const decision = hanging.host.allowQuit();
  await vi.advanceTimersByTimeAsync(5100);
  expect(await decision).toBe(true);
  const shown = JSON.stringify(vi.mocked(dialog.showMessageBox).mock.calls);
  expect(shown).not.toContain('WinError');
});

it('unknown local status stops everything without a warning dialog', async () => {
  const { host, local, win } = setup();
  local.list.mockRejectedValue(new Error('raw task receipt unavailable'));
  const stop = vi.spyOn(host, 'stop');
  expect(await host.allowQuit()).toBe(true);
  expect(stop).toHaveBeenCalledOnce();
  expect(dialog.showMessageBox).not.toHaveBeenCalled();
  expect(win.hide).not.toHaveBeenCalled();
});

it('an empty local task list permits idle close and quit while all solvers remain offline', async () => {
  const { host, local, service, win } = setup();
  service.list.mockRejectedValue(new Error('offline external solver'));
  win.callbacks.close({ preventDefault: vi.fn() });
  expect(app.quit).toHaveBeenCalledOnce();
  expect(win.close).not.toHaveBeenCalled();
  expect(await host.allowQuit()).toBe(true);
  expect(local.list).toHaveBeenCalledOnce();
  expect(service.list).not.toHaveBeenCalled();
  expect(local.cancel).not.toHaveBeenCalled();
  expect(dialog.showMessageBox).not.toHaveBeenCalled();
});
