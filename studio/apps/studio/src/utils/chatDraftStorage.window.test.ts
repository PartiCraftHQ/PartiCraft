import { beforeEach, describe, expect, it, vi } from 'vitest';

beforeEach(() => {
  localStorage.clear();
  window.sessionStorage.clear();
  vi.resetModules();
});

describe('window-owned welcome drafts', () => {
  it('isolates all welcome lanes between windows and recovers them after a reload', async () => {
    const first = await import('./chatDraftStorage');
    const scope = { sessionId: null, directory: '/same/project' };
    const lanes = ['text', 'pasted-images', 'local-files', 'references'];
    const firstKeys = lanes.map((lane) => first.chatDraftKey(scope, lane));
    firstKeys.forEach((key, index) => first.writeChatDraft(key, `window-one-${index}`, (v) => v));
    const firstWindowStorage = window.sessionStorage.getItem('particraft.welcome-draft-owner')!;
    const sessionKey = first.chatDraftKey({ ...scope, sessionId: 'real-session' }, 'text');
    first.writeChatDraft(sessionKey, 'conversation draft', (v) => v);

    // A new BrowserWindow has an independent window.sessionStorage, with the same
    // project and shared origin localStorage as the original window.
    window.sessionStorage.clear();
    vi.resetModules();
    const second = await import('./chatDraftStorage');
    for (const [index, lane] of lanes.entries()) {
      const key = second.chatDraftKey(scope, lane);
      expect(key).not.toBe(firstKeys[index]);
      expect(second.readChatDraft(key, '', String)).toBe('');
    }
    expect(second.chatDraftKey({ ...scope, sessionId: 'real-session' }, 'text')).toBe(sessionKey);
    expect(second.readChatDraft(sessionKey, '', String)).toBe('conversation draft');

    // Reloading the first window must recover its own unsent attachments/text.
    window.sessionStorage.setItem('particraft.welcome-draft-owner', firstWindowStorage);
    vi.resetModules();
    const reloaded = await import('./chatDraftStorage');
    lanes.forEach((lane, index) => {
      const key = reloaded.chatDraftKey(scope, lane);
      expect(key).toBe(firstKeys[index]);
      expect(reloaded.readChatDraft(key, '', String)).toBe(`window-one-${index}`);
    });
  });
});
