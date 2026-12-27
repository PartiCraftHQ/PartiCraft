import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type SetStateAction } from 'react';
import {
  chatDraftChanged,
  chatDraftKey,
  chatDraftRevision,
  forwardChatDraft,
  hasChatDraft,
  pendingChatDraftKey,
  readCurrentChatDraft,
  retainChatDraft,
  resolveChatDraftKey,
  writeChatDraft,
  type ChatDraftScope,
} from '../utils/chatDraftStorage';
import { captureSessionLifecycle, isCurrentSessionLifecycle } from '../acp/sessionLifecycle';

/** Persist a small lane of a conversation draft; old async callbacks keep their own key. */
export function useChatDraftState<T>(
  scope: ChatDraftScope | undefined,
  lane: string,
  initial: T,
  decode: (value: unknown) => T,
  encode: (value: T) => unknown,
  pending?: { identity: string | null; merge: (pending: T, saved: T) => T }
): [T, (update: SetStateAction<T>) => void, string | null, () => string | null] {
  const resolvedKey = scope ? chatDraftKey(scope, lane) : null;
  const pendingKey = pending?.identity ? pendingChatDraftKey(pending.identity, lane) : null;
  const persistentKey = resolvedKey ?? pendingKey;
  const sessionId = scope?.sessionId ?? pending?.identity ?? null;
  const generation = useMemo(() => captureSessionLifecycle(sessionId), [sessionId]);
  const key =
    persistentKey ?? (pending ? JSON.stringify(['pending', pending.identity, lane]) : null);
  const values = useRef(new Map<string | null, T>());
  const activeKey = useRef(key);
  activeKey.current = key;
  const mounted = useRef(true);
  const writing = useRef(false);
  const localRevision = useRef(0);
  const getValue = (): T => {
    if (persistentKey)
      values.current.set(key, readCurrentChatDraft(persistentKey, initial, decode));
    else if (!values.current.has(key)) values.current.set(key, initial);
    return values.current.get(key)!;
  };
  const [state, setState] = useState<{ key: string | null; generation: number; value: T }>(() => ({
    key,
    generation,
    value: getValue(),
  }));
  const [error, setError] = useState<string | null>(null);
  const value = state.key === key && state.generation === generation ? state.value : getValue();

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  // Bind a new scope before the composer transfers its unsent draft into the live lanes.
  useLayoutEffect(() => {
    if (!isCurrentSessionLifecycle(sessionId, generation)) return;
    const release = persistentKey ? retainChatDraft(persistentKey) : undefined;
    let next = getValue();
    const adoptPending = Boolean(
      resolvedKey &&
      pendingKey &&
      hasChatDraft(pendingKey) &&
      resolveChatDraftKey(pendingKey) === pendingKey
    );
    if (adoptPending && pending && pendingKey) {
      next = pending.merge(readCurrentChatDraft(pendingKey, initial, decode), next);
    }
    values.current.set(key, next);
    setState({ key, generation, value: next });
    // Persist an explicitly supplied unsent seed as well as later edits. The
    // value was restored first, so this cannot replace an existing draft.
    writing.current = true;
    try {
      let failure = persistentKey ? writeChatDraft(persistentKey, next, encode, generation) : null;
      if (!failure && resolvedKey && pendingKey && hasChatDraft(pendingKey))
        failure = forwardChatDraft(pendingKey, resolvedKey, generation);
      setError(failure);
    } finally {
      writing.current = false;
    }
    if (!persistentKey) return release;
    const refresh = (event: Event) => {
      if (!isCurrentSessionLifecycle(sessionId, generation)) return;
      if (writing.current) return;
      const changedKey =
        event instanceof StorageEvent
          ? event.key
          : (event as CustomEvent<{ key: string }>).detail?.key;
      if (
        changedKey !== resolveChatDraftKey(persistentKey) &&
        changedKey !== persistentKey &&
        changedKey !== null
      )
        return;
      const next = readCurrentChatDraft(persistentKey, initial, decode);
      values.current.set(key, next);
      setState({ key, generation, value: next });
    };
    window.addEventListener(chatDraftChanged, refresh);
    window.addEventListener('storage', refresh);
    return () => {
      window.removeEventListener(chatDraftChanged, refresh);
      window.removeEventListener('storage', refresh);
      release?.();
    };
    // The lane codec and initial seed are stable; an edited seed is handled by its owner.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, persistentKey, sessionId, generation]);

  const update = useCallback(
    (action: SetStateAction<T>) => {
      if (!isCurrentSessionLifecycle(sessionId, generation)) return;
      const targetStorageKey = persistentKey ? resolveChatDraftKey(persistentKey) : null;
      const targetKey = targetStorageKey ?? key;
      const previous = targetStorageKey
        ? readCurrentChatDraft(targetStorageKey, initial, decode)
        : (values.current.get(targetKey) ?? initial);
      const next = typeof action === 'function' ? (action as (value: T) => T)(previous) : action;
      if (!Object.is(previous, next)) localRevision.current += 1;
      values.current.set(targetKey, next);
      writing.current = true;
      let failure: string | null;
      try {
        failure = targetStorageKey ? writeChatDraft(targetStorageKey, next, encode, generation) : null;
        if (!failure && resolvedKey && pendingKey && hasChatDraft(pendingKey))
          failure = forwardChatDraft(pendingKey, resolvedKey, generation);
      } finally {
        writing.current = false;
      }
      const activeStorageKey = activeKey.current ? resolveChatDraftKey(activeKey.current) : null;
      if (
        mounted.current &&
        (activeKey.current === targetKey || activeStorageKey === targetStorageKey)
      ) {
        setState({ key: activeKey.current, generation, value: next });
        setError(failure);
      }
    },
    // A setter keeps the scope that created it, including after an async operation.
    // Its lane codec is fixed; changed input seeds are applied by the owner.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [key, persistentKey, sessionId, generation]
  );
  const revision = useCallback(() => {
    if (!isCurrentSessionLifecycle(sessionId, generation)) return null;
    const target = persistentKey ? resolveChatDraftKey(persistentKey) : null;
    return target ? chatDraftRevision(target) : String(localRevision.current);
  }, [key, persistentKey, sessionId, generation]);
  return [value, update, error, revision];
}
