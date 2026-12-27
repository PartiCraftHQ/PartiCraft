import { expect, it, vi } from 'vitest';
import { createQuitCoordinator, quitFailureDetail } from './quitCoordinator';

function setup() {
  const order: string[] = [];
  const dependencies = {
    chooseNative: vi.fn(async () => 'save' as const),
    allowQuit: vi.fn(async () => true),
    stopNative: vi.fn(async () => {
      order.push('native');
    }),
    stopAgents: vi.fn(async () => {
      order.push('agents');
    }),
    stopServices: vi.fn(async () => {
      order.push('services');
    }),
    finish: vi.fn(() => {
      order.push('finish');
    }),
    aborted: vi.fn(),
    failed: vi.fn(async (_error: unknown, _intent: string) => {}),
  };
  return { dependencies, order, coordinator: createQuitCoordinator(dependencies) };
}

it('awaits native save before releasing Agent child jobs and owned services', async () => {
  const { coordinator, dependencies, order } = setup();
  expect(await coordinator.request()).toBe(true);
  expect(order).toEqual(['native', 'agents', 'services', 'finish']);
  expect(dependencies.stopNative).toHaveBeenCalledWith(true);
  expect(coordinator.isApproved()).toBe(true);
});

it('schedules restart only after all cleanup succeeds', async () => {
  const { coordinator, dependencies } = setup();
  expect(await coordinator.request('restart')).toBe(true);
  expect(dependencies.finish).toHaveBeenCalledWith('restart');
});

it('does not schedule any restart or cleanup when the user returns', async () => {
  const { coordinator, dependencies } = setup();
  dependencies.chooseNative.mockResolvedValue('cancel' as never);
  expect(await coordinator.request('restart')).toBe(false);
  expect(dependencies.finish).not.toHaveBeenCalled();
  expect(dependencies.allowQuit).not.toHaveBeenCalled();
});

it('respects the job-host explicit keep-running or return choice', async () => {
  const { coordinator, dependencies } = setup();
  dependencies.allowQuit.mockResolvedValue(false);
  expect(await coordinator.request()).toBe(false);
  expect(dependencies.stopNative).not.toHaveBeenCalled();
});

it('passes discard without silently switching back to save', async () => {
  const { coordinator, dependencies } = setup();
  dependencies.chooseNative.mockResolvedValue('discard' as never);
  await coordinator.request();
  expect(dependencies.stopNative).toHaveBeenCalledWith(false);
});

it('coalesces close/restart requests while a decision is pending', async () => {
  const { coordinator, dependencies } = setup();
  let accept!: (choice: 'save') => void;
  dependencies.chooseNative.mockImplementation(
    () =>
      new Promise((resolve) => {
        accept = resolve;
      })
  );
  const first = coordinator.request('quit');
  expect(coordinator.isQuitting()).toBe(true);
  const second = coordinator.request('restart');
  expect(first).toBe(second);
  accept('save');
  await first;
  expect(dependencies.chooseNative).toHaveBeenCalledTimes(1);
  expect(dependencies.finish).toHaveBeenCalledWith('quit');
});

it('keeps the app and restores monitoring after a refused native save, and permits retry', async () => {
  const { coordinator, dependencies } = setup();
  dependencies.stopNative.mockRejectedValueOnce(new Error('busy native save'));
  expect(await coordinator.request('restart')).toBe(false);
  expect(dependencies.stopAgents).not.toHaveBeenCalled();
  expect(dependencies.finish).not.toHaveBeenCalled();
  expect(dependencies.aborted).toHaveBeenCalledTimes(1);
  expect(coordinator.isApproved()).toBe(false);
  expect(coordinator.isQuitting()).toBe(false);
  expect(await coordinator.request('restart')).toBe(true);
  expect(dependencies.finish).toHaveBeenCalledTimes(1);
});

it.each(['stopAgents', 'stopServices'] as const)(
  'does not quit on an unconfirmed %s',
  async (stage) => {
    const { coordinator, dependencies } = setup();
    dependencies[stage].mockRejectedValue(new Error('exit not confirmed'));
    expect(await coordinator.request()).toBe(false);
    expect(dependencies.finish).not.toHaveBeenCalled();
    expect(dependencies.failed).toHaveBeenCalledTimes(1);
  }
);

it('does not lose exit refusal if the error dialog cannot be shown', async () => {
  const { coordinator, dependencies } = setup();
  dependencies.stopNative.mockRejectedValue(new Error('not confirmed'));
  dependencies.failed.mockRejectedValue(new Error('dialog unavailable'));
  expect(await coordinator.request()).toBe(false);
  expect(coordinator.isApproved()).toBe(false);
});

it('still stops solver trees when Agent cleanup fails, and allows an explicit retry', async () => {
  const { coordinator, dependencies } = setup();
  dependencies.stopAgents.mockRejectedValueOnce(new Error('Agent PID 123 refused'));
  expect(await coordinator.request()).toBe(false);
  expect(dependencies.stopServices).toHaveBeenCalledTimes(1);
  expect(dependencies.finish).not.toHaveBeenCalled();
  expect(String(dependencies.failed.mock.calls[0][0])).toContain('PID 123');
  expect(await coordinator.request()).toBe(true);
});

it('shows localized recovery instructions and retains exact process diagnostics', () => {
  const error = new Error('计算服务 PID 456：access denied');
  expect(quitFailureDetail(error, 'zh-CN')).toContain('返回软件重试，或选择不保存退出');
  expect(quitFailureDetail(error, 'zh-CN')).toContain('PID 456');
  expect(quitFailureDetail(error, 'en')).toContain('retry or quit without saving');
  expect(quitFailureDetail(error, 'en')).toContain('PID 456');
});
