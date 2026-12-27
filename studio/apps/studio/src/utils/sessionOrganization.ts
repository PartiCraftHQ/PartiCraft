import { useEffect, useState } from 'react';

const STORAGE_KEY = 'particraft.session-organization.v1';

export interface SessionOrganizationState {
  pinnedIds: string[];
  archivedIds: string[];
  unreadIds: string[];
}

function emptyState(): SessionOrganizationState {
  return {
    pinnedIds: [],
    archivedIds: [],
    unreadIds: [],
  };
}

function uniqueStringList(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  const seen = new Set<string>();
  const out: string[] = [];
  for (const item of value) {
    if (typeof item === 'string' && item && !seen.has(item)) {
      seen.add(item);
      out.push(item);
    }
  }
  return out;
}

function loadFromStorage(): SessionOrganizationState {
  if (typeof window === 'undefined' || typeof localStorage === 'undefined') {
    return emptyState();
  }
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return emptyState();
    const parsed = JSON.parse(raw) as Partial<SessionOrganizationState> | null;
    if (!parsed || typeof parsed !== 'object') return emptyState();
    return {
      pinnedIds: uniqueStringList(parsed.pinnedIds),
      archivedIds: uniqueStringList(parsed.archivedIds),
      unreadIds: uniqueStringList(parsed.unreadIds),
    };
  } catch {
    return emptyState();
  }
}

let currentState: SessionOrganizationState = loadFromStorage();
let initialized = true;
const listeners = new Set<(state: SessionOrganizationState) => void>();

function cloneState(state: SessionOrganizationState): SessionOrganizationState {
  return {
    pinnedIds: [...state.pinnedIds],
    archivedIds: [...state.archivedIds],
    unreadIds: [...state.unreadIds],
  };
}

function persistAndNotify(next: SessionOrganizationState): void {
  currentState = next;
  if (typeof window !== 'undefined' && typeof localStorage !== 'undefined') {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(currentState));
    } catch (error) {
      console.warn('[sessionOrganization] Failed to persist state:', error);
    }
  }
  const snapshot = cloneState(currentState);
  for (const listener of listeners) {
    try {
      listener(snapshot);
    } catch (error) {
      console.warn('[sessionOrganization] Listener error:', error);
    }
  }
}

export function getSessionOrganizationState(): SessionOrganizationState {
  if (!initialized) {
    currentState = loadFromStorage();
    initialized = true;
  }
  return cloneState(currentState);
}

export function subscribeSessionOrganization(
  listener: (state: SessionOrganizationState) => void
): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useSessionOrganization(): SessionOrganizationState {
  const [state, setState] = useState<SessionOrganizationState>(() =>
    getSessionOrganizationState()
  );

  useEffect(() => {
    setState(getSessionOrganizationState());
    return subscribeSessionOrganization(setState);
  }, []);

  return state;
}

export function isSessionPinned(sessionId: string, state = currentState): boolean {
  return state.pinnedIds.includes(sessionId);
}

export function isSessionArchived(sessionId: string, state = currentState): boolean {
  return state.archivedIds.includes(sessionId);
}

export function isSessionUnread(sessionId: string, state = currentState): boolean {
  return state.unreadIds.includes(sessionId);
}

export function togglePinSession(sessionId: string): boolean {
  if (!sessionId) return false;
  const wasPinned = currentState.pinnedIds.includes(sessionId);
  const pinnedIds = wasPinned
    ? currentState.pinnedIds.filter((id) => id !== sessionId)
    : [sessionId, ...currentState.pinnedIds];
  // Pinning an archived session automatically restores it so it is immediately reachable.
  const archivedIds = wasPinned
    ? currentState.archivedIds
    : currentState.archivedIds.filter((id) => id !== sessionId);
  persistAndNotify({ ...currentState, pinnedIds, archivedIds });
  return !wasPinned;
}

export function toggleArchiveSession(sessionId: string): boolean {
  if (!sessionId) return false;
  const wasArchived = currentState.archivedIds.includes(sessionId);
  const archivedIds = wasArchived
    ? currentState.archivedIds.filter((id) => id !== sessionId)
    : [sessionId, ...currentState.archivedIds];
  const pinnedIds = wasArchived
    ? currentState.pinnedIds
    : currentState.pinnedIds.filter((id) => id !== sessionId);
  const unreadIds = wasArchived
    ? currentState.unreadIds
    : currentState.unreadIds.filter((id) => id !== sessionId);
  persistAndNotify({ pinnedIds, archivedIds, unreadIds });
  return !wasArchived;
}

export function markSessionUnread(sessionId: string): void {
  if (!sessionId || currentState.unreadIds.includes(sessionId)) return;
  persistAndNotify({
    ...currentState,
    unreadIds: [...currentState.unreadIds, sessionId],
  });
}

export function clearSessionUnread(sessionId: string): void {
  if (!sessionId || !currentState.unreadIds.includes(sessionId)) return;
  persistAndNotify({
    ...currentState,
    unreadIds: currentState.unreadIds.filter((id) => id !== sessionId),
  });
}

export function pruneDeletedSessionOrganization(sessionId: string): void {
  if (!sessionId) return;
  const hasAny =
    currentState.pinnedIds.includes(sessionId) ||
    currentState.archivedIds.includes(sessionId) ||
    currentState.unreadIds.includes(sessionId);
  if (!hasAny) return;
  persistAndNotify({
    pinnedIds: currentState.pinnedIds.filter((id) => id !== sessionId),
    archivedIds: currentState.archivedIds.filter((id) => id !== sessionId),
    unreadIds: currentState.unreadIds.filter((id) => id !== sessionId),
  });
}

export function filterAndSortSessions<T extends { id: string; name?: string | null }>(
  sessions: readonly T[],
  state: SessionOrganizationState,
  options: { query?: string; showArchived?: boolean } = {}
): T[] {
  const archivedSet = new Set(state.archivedIds);
  const pinnedOrder = new Map(state.pinnedIds.map((id, index) => [id, index]));
  const normalizedQuery = (options.query ?? '').trim().toLowerCase();
  const showArchived = options.showArchived === true;

  const filtered = sessions.filter((session) => {
    const archived = archivedSet.has(session.id);
    if (showArchived ? !archived : archived) {
      return false;
    }
    if (!normalizedQuery) return true;
    const title = (session.name ?? '').toLowerCase();
    return title.includes(normalizedQuery) || session.id.toLowerCase().includes(normalizedQuery);
  });

  if (showArchived || pinnedOrder.size === 0) {
    return filtered;
  }

  return [...filtered].sort((a, b) => {
    const aPin = pinnedOrder.get(a.id);
    const bPin = pinnedOrder.get(b.id);
    if (aPin !== undefined && bPin !== undefined) return aPin - bPin;
    if (aPin !== undefined) return -1;
    if (bPin !== undefined) return 1;
    return 0;
  });
}

/** Reload from localStorage (useful after storage clears in tests). */
export function resetSessionOrganizationForTests(): void {
  currentState = loadFromStorage();
  initialized = true;
  const snapshot = cloneState(currentState);
  for (const listener of listeners) {
    listener(snapshot);
  }
}
