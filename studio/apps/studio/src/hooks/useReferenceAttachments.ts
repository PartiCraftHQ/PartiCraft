import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { NativeGeometryReference } from '../geometry/types';
import type { GeometryReference } from '../workflow/types';
import type { DroppedFile } from './useFileDrop';
import { getAttachmentPath } from '../utils/fileAttachment';
import {
  chatDraftKey,
  readChatDraft,
  readCurrentChatDraft,
  retainChatDraft,
  writeChatDraft,
} from '../utils/chatDraftStorage';
import { captureSessionLifecycle, isCurrentSessionLifecycle } from '../acp/sessionLifecycle';
import {
  nativeReferenceAttachment,
  surfaceReferenceAttachment,
  textReferenceAttachment,
} from '../utils/referenceAttachments';

export interface ReferenceAttachment extends DroppedFile {
  origin: 'native' | 'surface' | 'text';
  referenceId: string;
  snapshot: string;
  /** One instruction belongs to this exact reference snapshot, not the whole selection. */
  instruction?: string;
}

function nativeFaceKey(snapshot: string): string | undefined {
  try {
    const reference = JSON.parse(snapshot).reference;
    if (!reference?.subelements?.length || !reference.document || !reference.object) return;
    return JSON.stringify([
      reference.provider,
      reference.document,
      reference.object,
      [...reference.subelements].sort(),
    ]);
  } catch {
    return;
  }
}
const changedEvent = 'particraft:reference-attachments-changed';
const storageKey = (directory: string) => `particraft.reference-attachments:${directory}`;
function legacyLoad(directory: string): ReferenceAttachment[] {
  try {
    const value: unknown = JSON.parse(window.sessionStorage.getItem(storageKey(directory)) || '[]');
    return Array.isArray(value)
      ? value.filter(
          (item): item is ReferenceAttachment =>
            item &&
            typeof item.id === 'string' &&
            typeof item.name === 'string' &&
            typeof item.path === 'string' &&
            typeof item.referenceId === 'string' &&
            ['native', 'surface', 'text'].includes(item.origin)
        )
      : [];
  } catch {
    return [];
  }
}
function draftKey(directory: string, sessionId: string | null) {
  return chatDraftKey({ directory, sessionId }, 'references');
}
function clearLegacy(directory: string): string | null {
  try {
    window.sessionStorage.removeItem(storageKey(directory));
    return null;
  } catch (cause) {
    return `引用草稿已保存，但旧缓存清理失败：${String(cause)}`;
  }
}
function decodeReferences(value: unknown): ReferenceAttachment[] {
  if (!Array.isArray(value)) return [];
  return value
    .filter(
      (item): item is ReferenceAttachment =>
        item &&
        typeof item.id === 'string' &&
        typeof item.name === 'string' &&
        typeof item.path === 'string' &&
        typeof item.referenceId === 'string' &&
        ['native', 'surface', 'text'].includes(item.origin)
    )
    .map((item) => ({
      ...item,
      instruction: typeof item.instruction === 'string' ? item.instruction : undefined,
      ...(item.isLoading || !item.path
        ? { isLoading: false, error: item.error || '引用附件尚未保存完成，请重新引用。' }
        : {}),
    }));
}
function load(directory: string, sessionId: string | null): ReferenceAttachment[] {
  const legacy = decodeReferences(legacyLoad(directory));
  const current = readChatDraft<ReferenceAttachment[]>(
    draftKey(directory, sessionId),
    [],
    decodeReferences
  );
  const files = new Map<string, ReferenceAttachment>();
  for (const file of [...legacy, ...current]) {
    const identity = JSON.stringify([
      file.origin,
      file.referenceId,
      typeof file.snapshot === 'string' ? file.snapshot : file.path,
    ]);
    const previous = files.get(identity);
    if (!previous || (file.path && !file.error) || !previous.path) files.set(identity, file);
  }
  return [...files.values()];
}

/** Actual metadata files use the existing attachment transport, with no prompt rules. */
export function useReferenceAttachments(
  directory: string,
  surfaceReferences: GeometryReference[] = [],
  onAdded?: () => void,
  sessionId: string | null = null
) {
  const generation = useMemo(() => captureSessionLifecycle(sessionId), [sessionId]);
  const currentKey = useRef(draftKey(directory, sessionId));
  currentKey.current = draftKey(directory, sessionId);
  const addedCallback = useRef(onAdded);
  addedCallback.current = onAdded;
  const [state, setState] = useState(() => ({
    directory,
    sessionId,
    files: load(directory, sessionId),
  }));
  const [persistenceError, setPersistenceError] = useState<string | null>(null);
  const quoteIds = useRef(new Map<string, string>());
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const change = useCallback(
    (target: string, update: (files: ReferenceAttachment[]) => ReferenceAttachment[]) => {
      if (!isCurrentSessionLifecycle(sessionId, generation)) return;
      const key = draftKey(target, sessionId);
      const next = update(readCurrentChatDraft(key, load(target, sessionId), decodeReferences));
      const error = writeChatDraft(key, next, (files) => files, generation) ?? clearLegacy(target);
      if (mounted.current && currentKey.current === key) {
        setState({ directory: target, sessionId, files: next });
        setPersistenceError(error);
      }
      window.dispatchEvent(
        new CustomEvent(changedEvent, { detail: { directory: target, sessionId, files: next } })
      );
    },
    [sessionId, generation]
  );
  useEffect(() => {
    if (!isCurrentSessionLifecycle(sessionId, generation)) return;
    const release = retainChatDraft(draftKey(directory, sessionId));
    const refresh = (event?: Event) => {
      if (!isCurrentSessionLifecycle(sessionId, generation)) return;
      const detail = (
        event as
          | CustomEvent<{
              directory: string;
              sessionId: string | null;
              files: ReferenceAttachment[];
            }>
          | undefined
      )?.detail;
      const target = detail?.directory;
      if (target && (target !== directory || detail?.sessionId !== sessionId)) return;
      const key = draftKey(directory, sessionId);
      const files =
        detail?.files ?? readCurrentChatDraft(key, load(directory, sessionId), decodeReferences);
      setState({ directory, sessionId, files });
    };
    if (legacyLoad(directory).length) {
      const error = writeChatDraft(
        draftKey(directory, sessionId),
        load(directory, sessionId),
        (files) => files,
        generation
      );
      setPersistenceError(error ?? clearLegacy(directory));
    }
    refresh();
    window.addEventListener(changedEvent, refresh);
    return () => {
      window.removeEventListener(changedEvent, refresh);
      release();
    };
  }, [directory, sessionId, generation]);

  const append = useCallback(
    async (
      target: string,
      origin: ReferenceAttachment['origin'],
      referenceId: string,
      attachment: { name: string; content: string },
      faceKey?: string
    ) => {
      const id = `reference-${origin}-${window.crypto.randomUUID()}`;
      let reserved = false;
      change(target, (files) => {
        if (
          files.some(
            (file) =>
              file.origin === origin &&
              ((faceKey && nativeFaceKey(file.snapshot) === faceKey) ||
                (file.referenceId === referenceId && file.snapshot === attachment.content))
          )
        )
          return files;
        reserved = true;
        return [
          ...files,
          {
            id,
            path: '',
            name: attachment.name,
            type: 'application/json',
            isImage: false,
            isLoading: true,
            origin,
            referenceId,
            snapshot: attachment.content,
          },
        ];
      });
      if (!reserved) return;
      addedCallback.current?.();
      try {
        const file = new File([attachment.content], attachment.name, { type: 'application/json' });
        const path = await getAttachmentPath(file);
        if (!path?.trim()) throw new Error('引用附件未保存');
        change(target, (files) =>
          files.map((item) =>
            item.id === id ? { ...item, path, isLoading: false, error: undefined } : item
          )
        );
      } catch (error) {
        change(target, (files) =>
          files.map((item) =>
            item.id === id ? { ...item, isLoading: false, error: String(error) } : item
          )
        );
      }
    },
    [change]
  );

  useEffect(() => {
    const insert = (event: Event) => {
      const detail = (
        event as CustomEvent<{
          directory: string;
          sessionId?: string;
          references: NativeGeometryReference[];
        }>
      ).detail;
      // Unscoped legacy events cannot identify their conversation. Directory-only
      // delivery would also write to every mounted background chat in that project.
      if (
        !detail ||
        typeof detail.sessionId !== 'string' ||
        detail.sessionId !== sessionId ||
        detail.directory !== directory ||
        !Array.isArray(detail.references)
      )
        return;
      for (const reference of detail.references) {
        if (!reference?.id || !reference.label) continue;
        void append(
          directory,
          'native',
          reference.id,
          nativeReferenceAttachment(directory, reference),
          nativeFaceKey(nativeReferenceAttachment(directory, reference).content)
        );
      }
    };
    window.addEventListener('particraft:native-geometry-reference', insert);
    return () => window.removeEventListener('particraft:native-geometry-reference', insert);
  }, [directory, sessionId, append]);

  const surfaceKey = JSON.stringify(surfaceReferences);
  const observedSurfaceIds = useRef(new Map<string, Set<string>>());
  useEffect(() => {
    const items = JSON.parse(surfaceKey) as GeometryReference[];
    let seen = observedSurfaceIds.current.get(directory);
    if (!seen) {
      seen = new Set();
      observedSurfaceIds.current.set(directory, seen);
    }
    for (const reference of items) {
      const attachment = surfaceReferenceAttachment(directory, reference);
      const snapshot = reference.id + '\n' + attachment.content;
      if (seen.has(snapshot)) continue;
      seen.add(snapshot);
      void append(directory, 'surface', reference.id, attachment);
    }
  }, [directory, surfaceKey, append]);

  const remove = useCallback(
    (id: string) => {
      if (!isCurrentSessionLifecycle(sessionId, generation)) return;
      const previous = readCurrentChatDraft(
        draftKey(directory, sessionId),
        load(directory, sessionId),
        decodeReferences
      );
      const removed = previous.find((item) => item.id === id);
      for (const [key, value] of quoteIds.current)
        if (value === removed?.referenceId) quoteIds.current.delete(key);
      change(directory, (files) => files.filter((item) => item.id !== id));
      if (removed?.origin === 'surface') {
        if (
          !previous.some(
            (item) =>
              item.id !== id &&
              item.origin === 'surface' &&
              item.referenceId === removed.referenceId
          )
        ) {
          void Promise.resolve(
            window.electron?.workflow?.removeReference(directory, removed.referenceId)
          ).catch(() => undefined);
        }
      } else if (removed?.origin === 'native') {
        const ids = [
          ...new Set(
            previous
              .filter((item) => item.id !== id && item.origin === 'native')
              .map((item) => item.referenceId)
          ),
        ];
        void Promise.resolve(window.electron?.geometry?.selectReferences?.(directory, ids)).catch(
          () => undefined
        );
      }
    },
    [directory, sessionId, generation, change]
  );
  const setInstruction = useCallback(
    (id: string, instruction: string) => {
      change(directory, (files) =>
        files.map((file) => (file.id === id ? { ...file, instruction } : file))
      );
    },
    [directory, change]
  );
  const clear = useCallback(
    (ids?: readonly string[], submittedInstructions?: Readonly<Record<string, string>>) => {
      if (!isCurrentSessionLifecycle(sessionId, generation)) return;
      const removed = readCurrentChatDraft(
        draftKey(directory, sessionId),
        load(directory, sessionId),
        decodeReferences
      ).filter(
        (file) =>
          (!ids || ids.includes(file.id)) &&
          (!submittedInstructions ||
            (file.instruction ?? '') === (submittedInstructions[file.id] ?? ''))
      );
      const removedIds = new Set(removed.map((file) => file.id));
      change(directory, (files) => files.filter((file) => !removedIds.has(file.id)));
      for (const key of quoteIds.current.keys())
        if (
          key.startsWith(directory + '\n') &&
          (!ids || removed.some((file) => file.referenceId === quoteIds.current.get(key)))
        )
          quoteIds.current.delete(key);
    },
    [directory, sessionId, generation, change]
  );
  const quote = useCallback(
    (text: string) => {
      const key = directory + '\n' + text;
      const id = quoteIds.current.get(key) ?? window.crypto.randomUUID();
      quoteIds.current.set(key, id);
      return append(directory, 'text', id, textReferenceAttachment(directory, text));
    },
    [directory, append]
  );
  return {
    files:
      state.directory === directory && state.sessionId === sessionId
        ? state.files
        : load(directory, sessionId),
    persistenceError,
    remove,
    clear,
    quote,
    setInstruction,
  };
}
