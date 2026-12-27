import { beforeEach, expect, it, vi } from 'vitest';

beforeEach(() => {
  globalThis.sessionStorage.clear();
  globalThis.localStorage.clear();
  vi.resetModules();
});

it('restores the last explicit window model and effort across renderer reloads without saving arbitrary request data', async () => {
  const first = await import('../newChatModel');
  first.setNewChatModel({
    provider: 'api-b',
    name: 'model-b',
    request_params: { thinking_effort: 'low', credential: 'DO_NOT_STORE' },
  });
  expect(globalThis.sessionStorage.getItem('particraft.window-model-selection')).not.toContain(
    'DO_NOT_STORE'
  );
  expect(globalThis.localStorage.getItem('particraft.window-model-selection')).not.toContain(
    'DO_NOT_STORE'
  );
  vi.resetModules();
  const reloaded = await import('../newChatModel');
  expect(reloaded.getNewChatModel()).toEqual({
    provider: 'api-b',
    name: 'model-b',
    request_params: { thinking_effort: 'low' },
  });
  reloaded.setNewChatModel(null);
  expect(globalThis.sessionStorage.getItem('particraft.window-model-selection')).toBeNull();
  expect(globalThis.localStorage.getItem('particraft.window-model-selection')).toBeNull();
  vi.resetModules();
  expect((await import('../newChatModel')).getNewChatModel()).toBeNull();
});

it('falls back to localStorage on a freshly launched window while preserving window-local isolation', async () => {
  const first = await import('../newChatModel');
  first.setNewChatModel({
    provider: 'chatgpt_codex',
    name: 'gpt-5.4',
    request_params: { thinking_effort: 'high' },
  });

  // Simulate closing and reopening the app: sessionStorage starts empty, localStorage persists.
  globalThis.sessionStorage.clear();
  vi.resetModules();
  const restarted = await import('../newChatModel');
  expect(restarted.getNewChatModel()).toEqual({
    provider: 'chatgpt_codex',
    name: 'gpt-5.4',
    request_params: { thinking_effort: 'high' },
  });

  // Another window's sessionStorage choice takes priority over the shared localStorage backup.
  globalThis.sessionStorage.setItem(
    'particraft.window-model-selection',
    JSON.stringify({ provider: 'api-a', name: 'window-only-model' })
  );
  vi.resetModules();
  const isolatedWindow = await import('../newChatModel');
  expect(isolatedWindow.getNewChatModel()).toEqual({
    provider: 'api-a',
    name: 'window-only-model',
  });
});

it('ignores malformed window state without modifying provider defaults', async () => {
  globalThis.sessionStorage.setItem('particraft.window-model-selection', '{broken');
  expect((await import('../newChatModel')).getNewChatModel()).toBeNull();
});
