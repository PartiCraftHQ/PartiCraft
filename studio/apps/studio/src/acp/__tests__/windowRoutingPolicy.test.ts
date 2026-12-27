import { beforeEach, expect, it, vi } from 'vitest';

beforeEach(() => {
  globalThis.sessionStorage.clear();
  vi.resetModules();
});
it('restores Smart window preference separately from explicit model and effort', async () => {
  const { setWindowRoutingPolicy } = await import('../windowRoutingPolicy');
  setWindowRoutingPolicy({ policy: 'smart', providerId: 'configured-deepseek' });
  vi.resetModules();
  expect((await import('../windowRoutingPolicy')).getWindowRoutingPolicy()).toEqual({
    policy: 'smart',
    providerId: 'configured-deepseek',
  });
  expect(globalThis.sessionStorage.getItem('particraft.window-model-selection')).toBeNull();
});
it('ignores malformed policy and retains no arbitrary fields', async () => {
  globalThis.sessionStorage.setItem('particraft.window-routing-policy', '{broken');
  expect((await import('../windowRoutingPolicy')).getWindowRoutingPolicy()).toEqual({
    policy: 'manual',
  });
});
