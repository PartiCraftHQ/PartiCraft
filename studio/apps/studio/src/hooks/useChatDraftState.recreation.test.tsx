import { act, cleanup, renderHook } from '@testing-library/react';
import type { SessionInfo } from '@agentclientprotocol/sdk';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getAcpClient } from '../acp/acpConnection';
import { acpDeleteSession, acpNewSession } from '../acp/sessions';
import { finalizeSessionDeletion } from '../acp/sessionDeletion';
import { getAttachmentPath } from '../utils/fileAttachment';
import {
  chatDraftKey, clearSessionDrafts, decodeDraftText, encodeDraftText,
  forwardChatDraft, mergePendingDraftText, pendingChatDraftKey, writeChatDraft,
} from '../utils/chatDraftStorage';
import { captureSessionLifecycle } from '../acp/sessionLifecycle';
import { useChatDraftState } from './useChatDraftState';
import { useReferenceAttachments } from './useReferenceAttachments';
import type { DroppedFile } from './useFileDrop';
import { decodeDraftFiles, mergePendingDraftItems } from '../utils/draftFiles';
import { encodeDraftImages } from '../utils/draftImages';

vi.mock('../acp/acpConnection', () => ({ getAcpClient: vi.fn() }));
vi.mock('../utils/fileAttachment', () => ({ getAttachmentPath: vi.fn() }));

let sequence = 0;
let id: string;
const directory = 'E:/new-owned-conversation';
const textKey = (target = directory) => chatDraftKey({ sessionId: id, directory: target }, 'text');
function useText(target?: string) {
  return useChatDraftState(
    target ? { sessionId: id, directory: target } : undefined,
    'text', '', decodeDraftText, encodeDraftText,
    { identity: id, merge: mergePendingDraftText }
  );
}
function useFiles(lane: string, target?: string) {
  return useChatDraftState<DroppedFile[]>(
    target ? { sessionId: id, directory: target } : undefined,
    lane, [], decodeDraftFiles, encodeDraftImages,
    { identity: id, merge: mergePendingDraftItems }
  );
}
const file: DroppedFile = {
  id: 'new-file', path: 'E:/attachments/original.txt', name: 'original.txt',
  type: 'text/plain', isImage: false,
};
const image: DroppedFile = {
  id: 'new-image', path: 'E:/attachments/picture.png', imagePath: 'E:/attachments/picture.png',
  name: 'picture.png', type: 'image/png', isImage: true, dataUrl: 'data:image/png;base64,AA==',
};
function backend() {
  const client = {
    connection: { agent: { request: vi.fn().mockResolvedValue({ sessionId: id }) } },
    particraft: { sessionInfo_unstable: vi.fn().mockResolvedValue({ session: {
      sessionId: id, cwd: directory, title: '', _meta: { messageCount: 0 },
    } satisfies SessionInfo }) },
  };
  vi.mocked(getAcpClient).mockResolvedValue(
    client as unknown as Awaited<ReturnType<typeof getAcpClient>>
  );
  return client;
}
async function removeAcknowledgedSession() {
  await acpDeleteSession(id);
  act(() => {
    finalizeSessionDeletion(id);
    // The real App deletion listener owns the same metadata-only cleanup.
    expect(clearSessionDrafts(id)).toBeNull();
  });
}
async function createAcknowledgedSession() {
  await expect(acpNewSession('E:/project-root', undefined)).resolves.toMatchObject({ sessionId: id });
}
function stored(key: string) { return JSON.parse(localStorage.getItem(key) || 'null')?.value; }

beforeEach(() => {
  id = `actually-reused-${++sequence}`;
  localStorage.clear(); sessionStorage.clear(); vi.clearAllMocks(); backend();
  vi.mocked(getAttachmentPath).mockImplementation(async (file) => `E:/attachments/${file.name}`);
});
afterEach(cleanup);

describe('draft ownership after a real ACP acknowledgement reuses a deleted session ID', () => {
  it('persists the new text, file and image metadata through remount without restoring old metadata', async () => {
    const old = renderHook(() => useText('E:/deleted-conversation'));
    act(() => old.result.current[1]('Deleted old text'));
    old.unmount(); await removeAcknowledgedSession(); await createAcknowledgedSession();
    const current = renderHook(() => useText(directory));
    act(() => current.result.current[1]('New identity text'));
    expect(stored(textKey())).toBe('New identity text');
    current.unmount();
    const restored = renderHook(() => useText(directory));
    expect(restored.result.current[0]).toBe('New identity text');
    expect(localStorage.getItem(textKey('E:/deleted-conversation'))).toBeNull();
    for (const [lane, item] of [['local-files', file], ['pasted-images', image]] as const) {
      const metadata = renderHook(() => useFiles(lane, directory));
      act(() => metadata.result.current[1]([item])); metadata.unmount();
      const key = chatDraftKey({ sessionId: id, directory }, lane);
      expect(stored(key)).toEqual([expect.objectContaining({ id: item.id, path: item.path })]);
      expect(localStorage.getItem(key)).not.toContain('base64');
      const reloaded = renderHook(() => useFiles(lane, directory));
      expect(reloaded.result.current[0]).toEqual([expect.objectContaining({ id: item.id, path: item.path })]);
      reloaded.unmount();
    }
  });

  it.each([directory, undefined])('rejects an old %s setter even when the new identity reuses its exact lane key', async (target) => {
    const old = renderHook(() => useText(target));
    const staleSetter = old.result.current[1];
    act(() => staleSetter('Deleted old text'));
    old.unmount(); await removeAcknowledgedSession(); await createAcknowledgedSession();
    const current = renderHook(() => useText(target));
    act(() => current.result.current[1]('New identity text'));
    act(() => staleSetter(() => 'Late old completion'));
    expect(current.result.current[0]).toBe('New identity text');
    expect(stored(target ? textKey(target) : pendingChatDraftKey(id, 'text'))).toBe('New identity text');
  });

  it('does not let a deleted pending-directory callback follow the new identity forwarding marker', async () => {
    const old = renderHook(() => useText()); const staleSetter = old.result.current[1];
    old.unmount(); await removeAcknowledgedSession(); await createAcknowledgedSession();
    const initialProps: { target?: string } = { target: undefined };
    const pending = renderHook(({ target }: { target?: string }) => useText(target), { initialProps });
    act(() => pending.result.current[1]('New pending text'));
    pending.rerender({ target: directory });
    expect(pending.result.current[0]).toBe('New pending text');
    act(() => staleSetter('Old async text'));
    expect(stored(textKey())).toBe('New pending text');
    expect(JSON.parse(localStorage.getItem(pendingChatDraftKey(id, 'text'))!)).toEqual({
      version: 1, forwardTo: textKey(),
    });
  });

  it.each([
    { lane: 'local-files', target: directory, item: file },
    { lane: 'local-files', target: undefined, item: file },
    { lane: 'pasted-images', target: directory, item: image },
    { lane: 'pasted-images', target: undefined, item: image },
  ])('keeps the new $lane metadata when its old $target async setter completes', async ({ lane, target, item }) => {
    const old = renderHook(() => useFiles(lane, target)); const staleSetter = old.result.current[1];
    old.unmount(); await removeAcknowledgedSession(); await createAcknowledgedSession();
    const current = renderHook(() => useFiles(lane, target));
    act(() => current.result.current[1]([item]));
    const key = target ? chatDraftKey({ sessionId: id, directory: target }, lane) : pendingChatDraftKey(id, lane);
    const before = localStorage.getItem(key);
    act(() => staleSetter((items) => [...items, { ...item, id: 'old-late-item' }]));
    expect(localStorage.getItem(key)).toBe(before);
    expect(current.result.current[0].map((entry) => entry.id)).toEqual([item.id]);
  });

  it('does not refresh an old mounted owner into the new generation when it rerenders', async () => {
    const old = renderHook(() => useText(directory));
    await removeAcknowledgedSession(); await createAcknowledgedSession();
    const current = renderHook(() => useText(directory));
    act(() => current.result.current[1]('New identity text'));
    old.rerender();
    act(() => old.result.current[1]('Old owner rerender'));
    expect(stored(textKey())).toBe('New identity text');
  });

  it('rejects stale storage writes and provisional forwarding before touching either lane', async () => {
    const generation = captureSessionLifecycle(id);
    await removeAcknowledgedSession(); await createAcknowledgedSession();
    const current = renderHook(() => useText(directory));
    act(() => current.result.current[1]('Current saved text'));
    const pendingKey = pendingChatDraftKey(id, 'text');
    const before = localStorage.getItem(textKey());
    expect(writeChatDraft(textKey(), 'Stale direct write', encodeDraftText, generation)).toBeNull();
    expect(forwardChatDraft(pendingKey, textKey(), generation)).toBeNull();
    expect(localStorage.getItem(textKey())).toBe(before);
    expect(localStorage.getItem(pendingKey)).toBeNull();
  });

  it('does not let a callback created while deletion is pending write after recreation', async () => {
    await removeAcknowledgedSession();
    const closed = renderHook(() => useText(directory)); const staleSetter = closed.result.current[1];
    closed.unmount(); await createAcknowledgedSession();
    const current = renderHook(() => useText(directory));
    act(() => current.result.current[1]('New identity text'));
    act(() => staleSetter('Closed lifecycle callback'));
    expect(stored(textKey())).toBe('New identity text');
  });

  it('retains the write ban when the real new-session request is rejected', async () => {
    const client = backend(); await removeAcknowledgedSession();
    client.connection.agent.request.mockRejectedValueOnce(new Error('New rejected'));
    await expect(acpNewSession('E:/project-root', undefined)).rejects.toThrow('New rejected');
    const closed = renderHook(() => useText(directory));
    act(() => closed.result.current[1]('Cannot save a rejected creation'));
    expect(localStorage.getItem(textKey())).toBeNull();
  });

  it('keeps ordinary late callbacks working across nondeleted composer remounts', () => {
    const old = renderHook(() => useText(directory)); const setter = old.result.current[1];
    old.unmount(); const current = renderHook(() => useText(directory));
    act(() => setter('Legitimate late attachment completion'));
    expect(current.result.current[0]).toBe('Legitimate late attachment completion');
    expect(stored(textKey())).toBe('Legitimate late attachment completion');
  });

  it('does not let an old reference completion emit new-lifecycle metadata or change events', async () => {
    let finish!: (path: string) => void;
    vi.mocked(getAttachmentPath).mockImplementationOnce(() => new Promise<string>((resolve) => { finish = resolve; }));
    const old = renderHook(() => useReferenceAttachments(directory, [], undefined, id));
    let oldQuote!: Promise<void>;
    act(() => { oldQuote = old.result.current.quote('Deleted pending quote'); });
    old.unmount(); await removeAcknowledgedSession(); await createAcknowledgedSession();
    const current = renderHook(() => useReferenceAttachments(directory, [], undefined, id));
    await act(async () => current.result.current.quote('New actual quote'));
    const key = chatDraftKey({ sessionId: id, directory }, 'references');
    expect(stored(key)).toHaveLength(1);
    const before = localStorage.getItem(key); const changed = vi.fn();
    window.addEventListener('particraft:reference-attachments-changed', changed);
    try {
      await act(async () => { finish('E:/attachments/late-old-reference.json'); await oldQuote; });
      expect(localStorage.getItem(key)).toBe(before);
      expect(current.result.current.files).toHaveLength(1);
      expect(current.result.current.files[0].snapshot).toContain('New actual quote');
      expect(changed).not.toHaveBeenCalled();
    } finally { window.removeEventListener('particraft:reference-attachments-changed', changed); }
  });
});
