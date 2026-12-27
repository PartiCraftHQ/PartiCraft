import {
  captureSessionLifecycle,
  confirmSessionLifecycleDeleted,
  isCurrentSessionLifecycle,
  isSessionLifecycleDeleted,
} from '../acp/sessionLifecycle';

export interface ChatDraftScope {
  sessionId: string | null;
  directory: string;
}

const prefix = 'particraft.chat-draft.v1:';
const welcomeOwnerKey = 'particraft.welcome-draft-owner';
let welcomeOwner: string | undefined;

// Welcome pages have no conversation identity yet. Their drafts belong to the
// renderer window, while real conversation drafts still follow the session.
function welcomeDraftOwner(): string {
  if (welcomeOwner) return welcomeOwner;
  try {
    welcomeOwner = window.sessionStorage.getItem(welcomeOwnerKey) || window.crypto.randomUUID();
    window.sessionStorage.setItem(welcomeOwnerKey, welcomeOwner);
  } catch {
    welcomeOwner = window.crypto.randomUUID();
  }
  return welcomeOwner;
}
export const chatDraftChanged = 'particraft:chat-draft-changed';
const unsaved = new Map<
  string,
  { value: unknown; serialized?: string; revision: string; forwardTo?: string }
>();
// Keep live preview bytes only while a composer owns this lane. Async callbacks
// from an older composer must update the current draft, not their old snapshot.
const liveDrafts = new Map<
  string,
  { owners: number; current?: { serialized: string | null; value: unknown } }
>();

export function chatDraftKey(scope: ChatDraftScope, lane: string): string {
  return prefix + JSON.stringify(scope.sessionId === null
    ? [null, scope.directory, lane, welcomeDraftOwner()]
    : [scope.sessionId, scope.directory, lane]);
}

/** A null directory records an unresolved session, never a guessed project path. */
export function pendingChatDraftKey(sessionId: string, lane: string): string {
  return prefix + JSON.stringify([sessionId, null, lane]);
}

export function resolveChatDraftKey(key: string): string {
  const seen = new Set<string>();
  while (!seen.has(key)) {
    seen.add(key);
    try {
      const target =
        unsaved.get(key)?.forwardTo ?? JSON.parse(localStorage.getItem(key) || 'null')?.forwardTo;
      if (typeof target !== 'string' || !target.startsWith(prefix)) break;
      const from = JSON.parse(key.slice(prefix.length));
      const to = JSON.parse(target.slice(prefix.length));
      if (from[0] !== to[0] || from[1] !== null || from[2] !== to[2] || typeof to[1] !== 'string')
        break;
      key = target;
    } catch {
      break;
    }
  }
  return key;
}

export function hasChatDraft(key: string): boolean {
  if (unsaved.has(key)) return true;
  try {
    return localStorage.getItem(key) !== null;
  } catch {
    return false;
  }
}

/** Called only after the resolved lane was successfully saved. */
export function forwardChatDraft(
  key: string,
  target: string,
  generation = captureSessionLifecycle(sessionForKey(key))
): string | null {
  if (!isCurrentSessionLifecycle(sessionForKey(key), generation)) return null;
  const serialized = JSON.stringify({ version: 1, forwardTo: target });
  try {
    localStorage.setItem(key, serialized);
    unsaved.delete(key);
    liveDrafts.delete(key);
    window.dispatchEvent(new CustomEvent(chatDraftChanged, { detail: { key } }));
    return null;
  } catch (cause) {
    unsaved.set(key, { value: undefined, serialized, revision: serialized, forwardTo: target });
    return `草稿已保留，但临时草稿迁移标记未能保存：${String(cause)}`;
  }
}

function sessionForKey(key: string): string | null {
  try {
    return JSON.parse(key.slice(prefix.length))[0];
  } catch {
    return null;
  }
}

export function readChatDraft<T>(key: string, initial: T, decode: (value: unknown) => T): T {
  key = resolveChatDraftKey(key);
  if (isSessionLifecycleDeleted(sessionForKey(key) ?? '')) return initial;
  if (unsaved.has(key)) return unsaved.get(key)!.value as T;
  try {
    const stored = localStorage.getItem(key);
    if (stored === null) return initial;
    const record = JSON.parse(stored);
    return record?.version === 1 ? decode(record.value) : initial;
  } catch {
    return initial;
  }
}

export function retainChatDraft(key: string): () => void {
  key = resolveChatDraftKey(key);
  const lane = liveDrafts.get(key) ?? { owners: 0 };
  lane.owners += 1;
  liveDrafts.set(key, lane);
  return () => {
    lane.owners -= 1;
    if (lane.owners === 0 && liveDrafts.get(key) === lane) liveDrafts.delete(key);
  };
}

export function readCurrentChatDraft<T>(key: string, initial: T, decode: (value: unknown) => T): T {
  key = resolveChatDraftKey(key);
  if (isSessionLifecycleDeleted(sessionForKey(key) ?? '')) return initial;
  if (unsaved.has(key)) return unsaved.get(key)!.value as T;
  const lane = liveDrafts.get(key);
  try {
    const serialized = localStorage.getItem(key);
    if (lane?.current && lane.current.serialized === serialized) return lane.current.value as T;
    const record = serialized === null ? null : JSON.parse(serialized);
    const value = record?.version === 1 ? decode(record.value) : initial;
    if (lane) lane.current = { serialized, value };
    return value;
  } catch {
    return lane?.current ? (lane.current.value as T) : initial;
  }
}

/** Stable through remounts, but changes even if an edited text later returns to its old value. */
export function chatDraftRevision(key: string): string | null {
  key = resolveChatDraftKey(key);
  const pending = unsaved.get(key);
  if (pending) return pending.revision;
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

export function writeChatDraft<T>(
  key: string,
  value: T,
  encode: (value: T) => unknown,
  generation = captureSessionLifecycle(sessionForKey(key))
): string | null {
  if (!isCurrentSessionLifecycle(sessionForKey(key), generation)) return null;
  key = resolveChatDraftKey(key);
  if (isSessionLifecycleDeleted(sessionForKey(key) ?? '')) return null;
  let error: string | null = null;
  let serialized: string | undefined;
  try {
    const encoded = encode(value);
    const previous = unsaved.get(key)?.serialized ?? localStorage.getItem(key);
    let record: { version?: number; value?: unknown } | null = null;
    try {
      record = previous ? JSON.parse(previous) : null;
    } catch {
      // An unreadable old record is replaced by this genuine current draft.
    }
    serialized =
      previous && record?.version === 1 && JSON.stringify(record.value) === JSON.stringify(encoded)
        ? previous
        : JSON.stringify({ version: 1, revision: window.crypto.randomUUID(), value: encoded });
    localStorage.setItem(key, serialized);
    unsaved.delete(key);
    const lane = liveDrafts.get(key);
    if (lane) lane.current = { serialized, value };
  } catch (cause) {
    unsaved.set(key, { value, serialized, revision: serialized ?? window.crypto.randomUUID() });
    error = `草稿未能保存，当前内容仍保留。${String(cause)}`;
  }
  window.dispatchEvent(new CustomEvent(chatDraftChanged, { detail: { key } }));
  return error;
}

/** Remove draft metadata only. Shared or original attachment files are never deleted. */
export function clearSessionDrafts(sessionId: string): string | null {
  confirmSessionLifecycleDeleted(sessionId);
  const keys = new Set([...unsaved.keys(), ...liveDrafts.keys()]);
  try {
    for (let index = 0; index < localStorage.length; index++) {
      const key = localStorage.key(index);
      if (key?.startsWith(prefix)) keys.add(key);
    }
    for (const key of keys) {
      if (sessionForKey(key) !== sessionId) continue;
      unsaved.delete(key);
      liveDrafts.delete(key);
      localStorage.removeItem(key);
      window.dispatchEvent(new CustomEvent(chatDraftChanged, { detail: { key } }));
    }
    return null;
  } catch (cause) {
    return `会话已删除，但草稿缓存清理失败：${String(cause)}`;
  }
}

export const decodeDraftText = (value: unknown): string => (typeof value === 'string' ? value : '');
export const encodeDraftText = (value: string): string => value;

export const mergePendingDraftText = (pending: string, saved: string): string =>
  !pending || pending === saved ? saved : saved ? `${saved}\n${pending}` : pending;
