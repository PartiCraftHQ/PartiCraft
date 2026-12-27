import { beforeEach, expect, it, vi } from 'vitest';

type AppHandler = (event?: { preventDefault: () => void }) => unknown;

const mock = vi.hoisted(() => ({
  order: [] as string[],
  handlers: new Map<string, AppHandler>(),
  quit: vi.fn(),
  relaunch: vi.fn(),
  dialog: vi.fn(async () => ({ response: 2 })),
  allowQuit: vi.fn(async () => true),
  resume: vi.fn(),
  native: vi.fn(async (_options: { save: boolean }) => {}),
  sync: vi.fn(async () => {}),
  agents: vi.fn(async () => {}),
  services: vi.fn(async () => {}),
  cuda: vi.fn(async () => {}),
}));

vi.mock('electron', () => ({
  app: {
    isPackaged: true,
    on: (name: string, handler: AppHandler) => mock.handlers.set(name, handler),
    quit: mock.quit,
    relaunch: mock.relaunch,
  },
  BrowserWindow: { getAllWindows: () => [] },
  dialog: { showMessageBox: mock.dialog },
  globalShortcut: { unregisterAll: vi.fn() },
  powerSaveBlocker: { stop: vi.fn() },
}));
vi.mock('../tianix/bootstrap', () => ({ dataRoot: '.', runtimeRoot: '.', setupPreview: false }));
vi.mock('./gpuConfig', () => ({ installGpuCrashWatchdog: vi.fn(), markGpuBootHealthy: vi.fn() }));
vi.mock('./startupRecovery', () => ({ clearRuntimeState: vi.fn() }));
vi.mock('../tianix/solverProcess', () => ({ stopSolverService: mock.services }));
vi.mock('../utils/conversionUtils', () => ({ formatErrorForLogging: String }));
vi.mock('../utils/logger', () => ({ default: { error: vi.fn(), info: vi.fn() } }));
vi.mock('./agentProcess', () => ({
  agentServeLeases: { cleanupAll: mock.agents, activeLeaseCount: () => 0 },
}));
vi.mock('./environmentCheck', () => ({ stopCudaSetup: mock.cuda }));
vi.mock('./geometry', () => ({ nativeGeometryHost: { prepareQuit: mock.native } }));
vi.mock('./portableProjects', () => ({ flushPendingArchives: mock.sync }));
vi.mock('./jobs', () => ({
  jobHost: { allowQuit: mock.allowQuit, resumeAfterAbortedQuit: mock.resume },
}));
vi.mock('./windows', () => ({ windowPowerSaveBlockers: new Map() }));

beforeEach(() => {
  vi.resetModules();
  vi.clearAllMocks();
  mock.handlers.clear();
  mock.order.length = 0;
  mock.dialog.mockResolvedValue({ response: 2 });
  mock.allowQuit.mockImplementation(async () => {
    mock.order.push('jobs');
    return true;
  });
  mock.native.mockImplementation(async () => {
    mock.order.push('native');
  });
  mock.agents.mockImplementation(async () => {
    mock.order.push('agents');
  });
  mock.services.mockImplementation(async () => {
    mock.order.push('services');
  });
  mock.cuda.mockImplementation(async () => {
    mock.order.push('cuda');
  });
});

async function register() {
  const lifecycle = await import('./lifecycle');
  lifecycle.registerLifecycle();
  return lifecycle.quitCoordinator;
}

it('closes by saving without a native model question, then releases owned processes', async () => {
  const coordinator = await register();
  expect(await coordinator.request()).toBe(true);
  expect(mock.dialog).not.toHaveBeenCalled();
  expect(mock.native).toHaveBeenCalledExactlyOnceWith({ save: true });
  expect(mock.order).toEqual(['jobs', 'native', 'agents', 'services', 'cuda']);
  expect(mock.quit).toHaveBeenCalledTimes(1);
});

it('waits for pending archive writes and refuses to report an unsuccessful save as a clean quit', async () => {
  const coordinator = await register();
  mock.sync.mockRejectedValueOnce(new Error('archive conflict'));
  expect(await coordinator.request()).toBe(false);
  expect(mock.native).toHaveBeenCalledBefore(mock.sync);
  expect(mock.agents).not.toHaveBeenCalled();
  expect(mock.quit).not.toHaveBeenCalled();
  expect(await coordinator.request()).toBe(true);
  expect(mock.sync).toHaveBeenCalledTimes(2);
  expect(mock.quit).toHaveBeenCalledOnce();
});

it('uses the same save path for title-bar close and coalesces repeated close events', async () => {
  const coordinator = await register();
  let completeSave!: () => void;
  mock.native.mockImplementationOnce(() => new Promise<void>((resolve) => (completeSave = resolve)));
  const event = { preventDefault: vi.fn() };
  mock.handlers.get('before-quit')!(event);
  mock.handlers.get('before-quit')!(event);
  await Promise.resolve();
  await Promise.resolve();
  expect(mock.native).toHaveBeenCalledTimes(1);
  expect(mock.quit).not.toHaveBeenCalled();
  completeSave();
  expect(await coordinator.request()).toBe(true);
  expect(mock.dialog).not.toHaveBeenCalled();
  expect(mock.quit).toHaveBeenCalledTimes(1);
  mock.handlers.get('before-quit')!(event);
  expect(event.preventDefault).toHaveBeenCalledTimes(2);
});

it('retains a running-job refusal without saving or shutting down other processes', async () => {
  mock.allowQuit.mockResolvedValueOnce(false);
  const coordinator = await register();
  expect(await coordinator.request()).toBe(false);
  expect(mock.dialog).not.toHaveBeenCalled();
  expect(mock.native).not.toHaveBeenCalled();
  expect(mock.agents).not.toHaveBeenCalled();
  expect(mock.cuda).not.toHaveBeenCalled();
  expect(mock.quit).not.toHaveBeenCalled();
});

it('retains the window and recovery diagnostics when the final model save fails', async () => {
  mock.native.mockRejectedValueOnce(new Error('native save not confirmed'));
  const coordinator = await register();
  expect(await coordinator.request()).toBe(false);
  expect(mock.dialog).toHaveBeenCalledExactlyOnceWith(
    expect.objectContaining({
      type: 'warning',
      message: '退出尚未完成',
      detail: expect.stringContaining('native save not confirmed'),
    })
  );
  expect(mock.agents).not.toHaveBeenCalled();
  expect(mock.resume).toHaveBeenCalledTimes(1);
  expect(mock.quit).not.toHaveBeenCalled();
  expect(await coordinator.request()).toBe(true);
  expect(mock.native).toHaveBeenLastCalledWith({ save: true });
  expect(mock.dialog).toHaveBeenCalledTimes(1);
});

it('honors an explicit discard recovery without reintroducing the normal close question', async () => {
  vi.useFakeTimers({ toFake: ['setImmediate'] });
  try {
    mock.native.mockRejectedValueOnce(new Error('save timeout'));
    mock.dialog.mockResolvedValueOnce({ response: 1 });
    const coordinator = await register();
    expect(await coordinator.request()).toBe(false);
    expect(vi.getTimerCount()).toBe(1);
    await vi.runAllTimersAsync();
    expect(await coordinator.request()).toBe(true);
    expect(mock.native.mock.calls.map(([options]) => options.save)).toEqual([true, false]);
    expect(mock.dialog).toHaveBeenCalledTimes(1);
    expect(mock.quit).toHaveBeenCalledTimes(1);
  } finally {
    vi.useRealTimers();
  }
});

it('does not restart until the automatic save and process shutdown finish', async () => {
  const coordinator = await register();
  expect(await coordinator.request('restart')).toBe(true);
  expect(mock.native).toHaveBeenCalledWith({ save: true });
  expect(mock.dialog).not.toHaveBeenCalled();
  expect(mock.relaunch).toHaveBeenCalledTimes(1);
  expect(mock.quit).toHaveBeenCalledTimes(1);
});

it('starts the update helper after cleanup and quits without a second relaunch', async () => {
  const coordinator = await register();
  const handoff = vi.fn(async () => {
    expect(mock.quit).not.toHaveBeenCalled();
    expect(mock.services).toHaveBeenCalledOnce();
  });
  expect(await coordinator.request('update', handoff)).toBe(true);
  expect(mock.allowQuit).toHaveBeenCalledWith(true);
  expect(handoff).toHaveBeenCalledOnce();
  expect(mock.quit).toHaveBeenCalledOnce();
  expect(mock.relaunch).not.toHaveBeenCalled();
});

it('does not hand off when jobs appear during shutdown', async () => {
  const coordinator = await register();
  mock.allowQuit.mockResolvedValueOnce(false);
  const handoff = vi.fn();
  expect(await coordinator.request('update', handoff)).toBe(false);
  expect(handoff).not.toHaveBeenCalled();
  expect(mock.services).not.toHaveBeenCalled();
  expect(mock.quit).not.toHaveBeenCalled();
});
