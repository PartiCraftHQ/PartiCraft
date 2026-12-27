import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Eye, EyeOff, Focus, MessageSquarePlus, Undo2, LoaderCircle, RefreshCw } from 'lucide-react';
import { defineMessages, useIntl } from '../../i18n';
import type {
  NativeGeometryAPI,
  NativeGeometryAppearance,
  NativeGeometryReference,
  NativeGeometryState,
} from '../../geometry/types';
import { Button } from '../ui/button';
import { HintTooltip } from '../ui/Tooltip';
import { useTheme } from '../../contexts/ThemeContext';
import { themes } from '../../theme/theme-tokens';
import { captureSessionLifecycle, isCurrentSessionLifecycle } from '../../acp/sessionLifecycle';
import { canRetryNativeHost } from '../../geometry/nativeHostRecovery';
import { hasRunningEllipsis } from '../../utils';

const hostMessages = defineMessages({
  connecting: {
    id: 'nativeGeometry.hostConnecting',
    defaultMessage: 'Connecting the native modeling view…',
  },
  failed: {
    id: 'nativeGeometry.hostFailed',
    defaultMessage: 'The native view could not connect to this panel.',
  },
  capacityTitle: {
    id: 'nativeGeometry.capacityTitle',
    defaultMessage: 'Waiting for modeling resources',
  },
  capacityBody: {
    id: 'nativeGeometry.capacityBody',
    defaultMessage:
      'Other native views are currently using the available capacity. Your saved model is retained. This view will reopen automatically when capacity is available.',
  },
});

export function hasNativeGeometry(state: NativeGeometryState | null): boolean {
  return Boolean(state?.engine || state?.document || state?.task || state?.engineering);
}

/** Reads actual native publications without launching an engine for an empty chat. */
export function useNativeGeometryState(directory: string | null) {
  const [snapshot, setSnapshot] = useState<{
    directory: string;
    state: NativeGeometryState;
  } | null>(null);
  useEffect(() => {
    const api = window.electron?.geometry;
    if (!directory || !api) return;
    let disposed = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let previous: NativeGeometryState | null = null;
    const poll = async () => {
      try {
        const next = previous?.publication
          ? await api.state(directory, previous.publication)
          : await api.state(directory);
        if (disposed || next.unchanged) return;
        if (
          next.publication?.version &&
          next.publication.version === previous?.publication?.version
        )
          return;
        if (next.retained_fields?.length && !previous) return;
        const state = { ...next };
        for (const key of next.retained_fields ?? []) {
          if (previous) Object.assign(state, { [key]: previous[key] });
        }
        previous = state;
        setSnapshot({ directory, state });
      } catch {
        // Keep the last real publication while the native service reconnects.
        // A later poll recovers without starting or replacing the modeling task.
      } finally {
        if (!disposed) timer = setTimeout(poll, 500);
      }
    };
    void poll();
    return () => {
      disposed = true;
      clearTimeout(timer);
    };
  }, [directory]);
  // Effects run after rendering. A directory change must not render the old
  // project's model under the new identity, even for that first render: doing
  // so can restore its native process or insert its references in another chat.
  return snapshot?.directory === directory ? snapshot.state : null;
}

const toastSelector = '.pc-native-occluding-toast';

function hasVisibleOverlay(slot: {
  left: number;
  right: number;
  top: number;
  bottom: number;
}): boolean {
  return Array.from(
    document.querySelectorAll<HTMLElement>(
      `[role="dialog"], [role="alertdialog"], [role="menu"], [role="listbox"], [data-native-geometry-overlay], ${toastSelector}`
    )
  ).some((element) => {
    if (element.closest('[aria-hidden="true"]')) return false;
    const style = window.getComputedStyle(element);
    const rect = element.getBoundingClientRect();
    return (
      style.display !== 'none' &&
      style.visibility !== 'hidden' &&
      rect.width > 0 &&
      rect.height > 0 &&
      rect.left < slot.right &&
      rect.right > slot.left &&
      rect.top < slot.bottom &&
      rect.bottom > slot.top
    );
  });
}

type HostBounds = Parameters<NativeGeometryAPI['host']>[1];
type HostRequest = {
  api: NativeGeometryAPI;
  directory: string;
  bounds: HostBounds;
  appearance?: NativeGeometryAppearance;
  key: string;
  notify?: (ready: boolean, error?: string, retryable?: boolean) => void;
};
type HostLane = { pending?: HostRequest; inFlight: boolean; generation: number; lastKey?: string };
type HostQueue = { lanes: Map<string, HostLane> };
const hostQueues = new WeakMap<NativeGeometryAPI, HostQueue>();
type RecoveryPhase = 'idle' | 'opening' | 'waiting' | 'capacity' | 'recovered' | 'failed';
type RecoveryAttempt = {
  phase: RecoveryPhase;
  pid?: number;
  generation?: number;
  inFlight: boolean;
  error?: string;
  retryAt?: number;
  listeners: Set<() => void>;
};
const recoveries = new WeakMap<NativeGeometryAPI, Map<string, RecoveryAttempt>>();
const deliveredReferences = new WeakMap<NativeGeometryAPI, Map<string, Set<string>>>();

function recoveryRecords(api: NativeGeometryAPI) {
  let records = recoveries.get(api);
  if (!records) {
    records = new Map();
    recoveries.set(api, records);
  }
  return records;
}
function notifyRecovery(attempt: RecoveryAttempt) {
  attempt.listeners.forEach((listener) => listener());
}
function openNativeDocument(
  api: NativeGeometryAPI,
  directory: string,
  provider: string,
  attempt: RecoveryAttempt,
  restartFailed = false,
  restoreDeferred?: string
) {
  if (attempt.inFlight) return;
  attempt.phase = 'opening';
  attempt.inFlight = true;
  attempt.pid = undefined;
  attempt.generation = undefined;
  attempt.error = undefined;
  notifyRecovery(attempt);
  const opening = restoreDeferred
    ? api.open(directory, provider, { restoreDeferred })
    : restartFailed
      ? api.open(directory, provider, { restartFailed: true })
      : api.open(directory, provider);
  void opening
    .then((result) => {
      if (attempt.phase === 'recovered') return; // Actual ready state takes precedence.
      const capacity = result.engine?.capacity_wait === true && result.engine.pid === 0;
      attempt.phase = capacity ? 'capacity' : result.ok ? 'waiting' : 'failed';
      attempt.retryAt = capacity ? Date.now() + 5000 : undefined;
      attempt.pid = result.engine?.pid;
      attempt.generation = result.engine?.context_generation;
      attempt.error = result.ok || capacity ? undefined : result.error || result.summary;
    })
    .catch((error: unknown) => {
      attempt.phase = 'failed';
      attempt.error = error instanceof Error ? error.message : String(error);
    })
    .finally(() => {
      attempt.inFlight = false;
      notifyRecovery(attempt);
    });
}

function requestNativeHost(request: HostRequest) {
  let queue = hostQueues.get(request.api);
  if (!queue) {
    queue = { lanes: new Map() };
    hostQueues.set(request.api, queue);
  }
  let lane = queue.lanes.get(request.directory);
  if (!lane) {
    lane = { inFlight: false, generation: 0 };
    queue.lanes.set(request.directory, lane);
  }
  // Serialize each owned project, but a busy previous native GUI cannot hold
  // the next project's attach behind its acknowledgement. Main remains the
  // authority for the foreground surface and rejects late old-panel hides.
  lane.pending = request;
  lane.generation++;
  if (lane.inFlight) return;
  lane.inFlight = true;
  const current = lane;
  void (async () => {
    try {
      while (current.pending) {
        const next = current.pending;
        const generation = current.generation;
        current.pending = undefined;
        if (current.lastKey === next.key) {
          next.notify?.(Boolean(next.bounds));
          continue;
        }
        try {
          // A dispatched request can change the native surface even when a
          // newer request supersedes its ACK. Only the latest confirmed
          // operation may establish a key that later requests can reuse.
          current.lastKey = undefined;
          const result = next.bounds
            ? await next.api.host(next.directory, next.bounds, next.appearance)
            : await next.api.host(next.directory, null);
          if (current.generation !== generation) continue;
          if (result.ok) current.lastKey = next.key;
          next.notify?.(
            result.ok && Boolean(next.bounds),
            result.ok ? undefined : result.summary,
            !result.ok && (result.reason?.retryable ?? canRetryNativeHost(result.reason?.code))
          );
        } catch (error: unknown) {
          if (current.generation === generation)
            next.notify?.(false, error instanceof Error ? error.message : String(error));
        }
      }
    } finally {
      current.inFlight = false;
      // Keep only idle identity hints, never drop an active owner operation.
      if (queue!.lanes.size > 64) {
        for (const [directory, item] of queue!.lanes) {
          if (!item.inFlight && !item.pending && directory !== request.directory)
            queue!.lanes.delete(directory);
          if (queue!.lanes.size <= 64) break;
        }
      }
    }
  })();
}

/** The native UI owns its feature tree, selection modes and full upstream tools. */
export function NativeGeometryPanel({
  directory,
  sessionId,
  state,
  visible,
  onReady,
}: {
  directory: string;
  sessionId: string;
  state: NativeGeometryState;
  visible: boolean;
  onReady?: (ready: boolean) => void;
}) {
  const generation = useMemo(() => captureSessionLifecycle(sessionId), [sessionId]);
  const intl = useIntl();
  const { resolvedThemeId } = useTheme();
  const appearance = useMemo<NativeGeometryAppearance>(() => {
    const definition = themes[resolvedThemeId] ?? themes.light;
    const fallback = themes[definition.variant].tokens;
    const color = (key: keyof typeof definition.tokens) => {
      const value = definition.tokens[key];
      const hex = /^#(?:[\da-f]{3}|[\da-f]{6})$/i.test(value) ? value : fallback[key];
      return hex.length === 4
        ? `#${[...hex.slice(1)].map((character) => character.repeat(2)).join('')}`
        : hex;
    };
    return {
      theme: definition.variant,
      background: color('--color-background-primary'),
      surface: color('--color-background-secondary'),
      text: color('--color-text-primary'),
      muted: color('--color-text-secondary'),
      border: color('--color-border-primary'),
      accent: color('--color-background-info'),
    };
  }, [resolvedThemeId]);
  const appearanceRef = useRef(appearance);
  appearanceRef.current = appearance;
  const nativeIdentity = JSON.stringify([
    state.engine?.native_window,
    state.engine?.runtime_id,
    state.engine?.active_directory,
    state.engine?.context_generation,
  ]);
  const nativeIdentityRef = useRef(nativeIdentity);
  nativeIdentityRef.current = nativeIdentity;
  const refreshHostRef = useRef<(() => void) | null>(null);
  const chinese = intl.locale.startsWith('zh');
  const text = (zh: string, en: string) => (chinese ? zh : en);
  const slotRef = useRef<HTMLDivElement>(null);
  const [referenceError, setReferenceError] = useState(false);
  const [recoveryPhase, setRecoveryPhase] = useState<RecoveryPhase>('idle');
  const [recoveryError, setRecoveryError] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [hostFeedback, setHostFeedback] = useState<{
    directory: string;
    identity: string;
    ready: boolean;
    failed?: boolean;
    error?: string;
  }>();
  const currentHost =
    hostFeedback?.directory === directory && hostFeedback.identity === nativeIdentity
      ? hostFeedback
      : undefined;
  const selectionSequenceRef = useRef(0);
  const publicationPending = state.engine?.publication_pending === true;
  const nativeReady =
    state.engine?.status === 'ready' && Boolean(state.engine.native_window) && !publicationPending;
  // A running pre-upgrade engine still needs its HTML controls until it closes
  // normally. Chromium overlays cannot cover the native OpenGL surface, so the
  // new in-view tools must be installed by Qt before removing this fallback.
  const viewportControls = state.engine?.viewport_controls === true;
  const provider = state.engine?.provider ?? state.document?.provider ?? 'native';
  const recoveryKey = `${directory}\n${provider}`;
  const persistedDocument =
    state.document?.documents.some((document) => Boolean(document.path)) ?? false;
  const engineError = state.engine?.status === 'error';
  const capacityWait = state.engine?.capacity_wait === true && state.engine.pid === 0;
  const stopped = state.engine?.status === 'stopped' || engineError || capacityWait;
  const recovering =
    recoveryPhase === 'opening' || recoveryPhase === 'waiting' || recoveryPhase === 'capacity';
  const latestCheckpoint = state.task?.checkpoints.at(-1);
  const active = state.task?.status === 'running' || state.task?.status === 'queued';
  const title = state.document?.label || state.task?.title || text('原生建模', 'Native modeling');
  const nativeBusy = Boolean(
    active &&
    state.task?.execution?.mode !== 'worker' &&
    state.task_window?.active &&
    state.task_window.hidden &&
    state.task_window.task_id === state.task?.task_id
  );
  const [taskClock, setTaskClock] = useState(Date.now());
  useEffect(() => {
    if (!nativeBusy) return;
    setTaskClock(Date.now());
    const timer = setInterval(() => setTaskClock(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [nativeBusy, state.task?.task_id]);
  const phase = state.task?.phase;
  const phaseLabel = typeof phase === 'string' ? phase : phase?.label;
  const phaseCount =
    phase && typeof phase === 'object' && Number.isFinite(phase.current)
      ? `${phase.current}${Number.isFinite(phase.total) ? ` / ${phase.total}` : ''}${phase.unit ? ` ${phase.unit}` : ''}`
      : '';
  const startedAt = state.task?.started_at ?? state.task?.created_at;
  const taskElapsed =
    startedAt && Number.isFinite(startedAt)
      ? Math.max(0, Math.floor(taskClock / 1000 - startedAt))
      : null;
  useEffect(() => {
    const api = window.electron?.geometry;
    if (!api || (!persistedDocument && !engineError && !capacityWait)) {
      setRecoveryPhase('idle');
      return;
    }
    const records = recoveryRecords(api);
    let attempt = records.get(recoveryKey);
    if (!attempt && visible && stopped) {
      attempt = { phase: 'idle', inFlight: false, listeners: new Set() };
      records.set(recoveryKey, attempt);
    }
    if (!attempt) {
      setRecoveryPhase('idle');
      return;
    }
    const update = () => {
      setRecoveryPhase(attempt!.phase);
      setRecoveryError(attempt!.error);
    };
    attempt.listeners.add(update);
    // A successful restore is not a permanent exemption from future stops.
    // Reuse the normal open path for this new episode, including when another
    // project now owns the shared runtime. Failed attempts still require the
    // existing explicit retry; hidden panels never start a recovery.
    if (visible && stopped && attempt.phase === 'recovered' && !attempt.inFlight) {
      attempt.phase = 'idle';
    }
    if (
      nativeReady &&
      (!state.engine?.runtime_id || state.engine.active_directory === directory) &&
      attempt.phase !== 'recovered'
    ) {
      attempt.phase = 'recovered';
      notifyRecovery(attempt);
    } else if (
      stopped &&
      attempt.phase === 'waiting' &&
      attempt.pid === state.engine?.pid &&
      (attempt.generation === undefined ||
        state.engine?.context_generation === undefined ||
        state.engine.context_generation >= attempt.generation)
    ) {
      attempt.phase = 'failed';
      notifyRecovery(attempt);
    }
    update();
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    if (attempt.phase === 'idle' && visible && stopped && !engineError && !publicationPending) {
      if (capacityWait) {
        attempt.phase = 'capacity';
        attempt.retryAt ??= Date.now() + 5000;
        notifyRecovery(attempt);
      } else {
        openNativeDocument(api, directory, provider, attempt);
      }
    }
    if (attempt.phase === 'capacity' && visible && !nativeReady) {
      retryTimer = setTimeout(
        () => openNativeDocument(api, directory, provider, attempt!),
        Math.max(0, (attempt.retryAt ?? Date.now() + 5000) - Date.now())
      );
    }
    return () => {
      clearTimeout(retryTimer);
      attempt!.listeners.delete(update);
    };
  }, [
    directory,
    provider,
    recoveryKey,
    persistedDocument,
    engineError,
    capacityWait,
    stopped,
    nativeReady,
    publicationPending,
    state.engine?.pid,
    state.engine?.context_generation,
    state.engine?.runtime_id,
    state.engine?.active_directory,
    visible,
    recoveryPhase,
  ]);

  const restoreDocument = useCallback(() => {
    const api = window.electron?.geometry;
    if (!api || (!persistedDocument && !engineError)) return;
    const records = recoveryRecords(api);
    let attempt = records.get(recoveryKey);
    if (!attempt) {
      attempt = { phase: 'idle', inFlight: false, listeners: new Set() };
      records.set(recoveryKey, attempt);
    }
    setRecoveryPhase('opening');
    openNativeDocument(
      api,
      directory,
      provider,
      attempt,
      engineError,
      state.engine?.deferred_publication_id
    );
  }, [
    directory,
    provider,
    recoveryKey,
    persistedDocument,
    engineError,
    state.engine?.deferred_publication_id,
  ]);

  useEffect(() => {
    const api = window.electron?.geometry;
    const slot = slotRef.current;
    if (!api || !slot) return;
    let disposed = false;
    let scheduled = 0;
    let motionFrame = 0;
    let motionUntil = 0;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    let retryAttempts = 0;
    let lastSubmission: string | undefined;
    let confirmedIdentity: string | undefined;
    const submit = (bounds: HostBounds, occluded = false) => {
      const palette = bounds ? appearanceRef.current : undefined;
      const identity = nativeIdentityRef.current;
      const key = `${identity}:${JSON.stringify({ bounds, appearance: palette })}`;
      // Status DOM mutations must not endlessly retry a failed host request.
      // A new identity/layout or an explicit retry can submit it again.
      if (lastSubmission === key) return;
      lastSubmission = key;
      if (!disposed && !occluded && (!bounds || confirmedIdentity !== identity)) {
        confirmedIdentity = undefined;
        setHostFeedback({ directory, identity, ready: false });
        onReady?.(false);
      }
      requestNativeHost({
        api,
        directory,
        bounds,
        appearance: palette,
        key,
        notify: (ready, error, retryable) => {
          if (!disposed) {
            if (occluded) return;
            confirmedIdentity = ready ? identity : undefined;
            setHostFeedback({
              directory,
              identity,
              ready,
              failed: Boolean(bounds) && !ready && !retryable,
              error,
            });
            onReady?.(ready);
            clearTimeout(retryTimer);
            if (ready) retryAttempts = 0;
            else if (bounds && retryable) {
              // The service retains the desired placement. Retry only while
              // this same panel still owns a visible, ready native surface.
              retryTimer = setTimeout(
                () => {
                  if (disposed) return;
                  lastSubmission = undefined;
                  update();
                },
                Math.min(5000, 500 * 2 ** Math.min(retryAttempts++, 4))
              );
            }
          }
        },
      });
    };
    const update = () => {
      if (disposed) return;
      if (!visible || !nativeReady || nativeBusy || document.hidden) {
        submit(null);
        return;
      }
      const rect = slot.getBoundingClientRect();
      if (hasVisibleOverlay(rect)) {
        // A native child must yield to an overlapping Chromium popup. This is
        // temporary occlusion, not a lost connection or a different model.
        submit(null, true);
        return;
      }
      const pane = slot.closest('[role="tabpanel"]')?.getBoundingClientRect();
      // Bound child UI to the available viewport; it cannot cover the title bar
      // or adjacent chat when a panel scrolls, resizes or collapses.
      const left = Math.max(0, rect.left, pane?.left ?? 0);
      const top = Math.max(0, rect.top, pane?.top ?? 0);
      const right = Math.min(window.innerWidth, rect.right, pane?.right ?? window.innerWidth);
      const bottom = Math.min(window.innerHeight, rect.bottom, pane?.bottom ?? window.innerHeight);
      const width = Math.floor(right - left);
      const height = Math.floor(bottom - top);
      submit(
        width > 0 && height > 0
          ? {
              x: Math.round(left),
              y: Math.round(top),
              width,
              height,
            }
          : null
      );
    };
    const schedule = () => {
      if (disposed || scheduled) return;
      scheduled = requestAnimationFrame(() => {
        scheduled = 0;
        update();
      });
    };
    const followMotion = () => {
      motionUntil = window.performance.now() + 400;
      if (motionFrame) return;
      const tick = () => {
        motionFrame = 0;
        update();
        if (!disposed && window.performance.now() < motionUntil)
          motionFrame = requestAnimationFrame(tick);
      };
      motionFrame = requestAnimationFrame(tick);
    };
    const observer = new ResizeObserver(schedule);
    const followToast = (event: Event) => {
      if (event.target instanceof HTMLElement && event.target.matches(toastSelector))
        followMotion();
    };
    observer.observe(slot);
    if (slot.parentElement) observer.observe(slot.parentElement);
    const mutations = new MutationObserver(schedule);
    mutations.observe(document.body, {
      childList: true,
      subtree: true,
      attributes: true,
      attributeFilter: ['role', 'aria-hidden', 'data-state'],
    });
    window.addEventListener('resize', schedule);
    window.addEventListener('focus', schedule);
    window.addEventListener('scroll', schedule, true);
    window.addEventListener('transitionrun', followMotion, true);
    window.addEventListener('animationstart', followToast, true);
    window.addEventListener('animationend', followToast, true);
    document.addEventListener('visibilitychange', schedule);
    const refresh = () => {
      lastSubmission = undefined;
      update();
    };
    refreshHostRef.current = refresh;
    update();
    return () => {
      disposed = true;
      clearTimeout(retryTimer);
      if (refreshHostRef.current === refresh) refreshHostRef.current = null;
      onReady?.(false);
      observer.disconnect();
      mutations.disconnect();
      cancelAnimationFrame(scheduled);
      cancelAnimationFrame(motionFrame);
      window.removeEventListener('resize', schedule);
      window.removeEventListener('focus', schedule);
      window.removeEventListener('scroll', schedule, true);
      window.removeEventListener('transitionrun', followMotion, true);
      window.removeEventListener('animationstart', followToast, true);
      window.removeEventListener('animationend', followToast, true);
      document.removeEventListener('visibilitychange', schedule);
      submit(null);
    };
  }, [directory, visible, nativeReady, nativeBusy, state.engine?.native_window, onReady]);
  useEffect(() => {
    // A palette update must reach the native UI even at unchanged bounds.
    // Keep the current window attached instead of hiding it during a theme change.
    refreshHostRef.current?.();
  }, [appearance, nativeIdentity]);

  const referenceKey = JSON.stringify(state.references);
  const selectedReferenceKey = JSON.stringify(state.selected_references ?? []);
  const insertReferences = useCallback(
    async (references: NativeGeometryReference[]) => {
      const api = window.electron?.geometry;
      if (
        !api ||
        !references.length ||
        publicationPending ||
        !isCurrentSessionLifecycle(sessionId, generation)
      )
        return;
      const sequence = ++selectionSequenceRef.current;
      setReferenceError(false);
      try {
        const result = await api.selectReferences(
          directory,
          references.map((item) => item.id)
        );
        if (
          sequence !== selectionSequenceRef.current ||
          !isCurrentSessionLifecycle(sessionId, generation)
        )
          return;
        if (!result.ok) {
          setReferenceError(true);
          return;
        }
        window.dispatchEvent(
          new CustomEvent('particraft:native-geometry-reference', {
            detail: { directory, sessionId, references },
          })
        );
      } catch {
        if (sequence === selectionSequenceRef.current) setReferenceError(true);
      }
    },
    [directory, sessionId, generation, publicationPending]
  );
  useEffect(
    () => () => {
      selectionSequenceRef.current += 1;
    },
    [directory]
  );
  useEffect(() => {
    const api = window.electron?.geometry;
    if (!api) return;
    const references = JSON.parse(referenceKey) as NativeGeometryReference[];
    let directories = deliveredReferences.get(api);
    if (!directories) {
      directories = new Map();
      deliveredReferences.set(api, directories);
    }
    let delivered = directories.get(directory);
    if (!delivered) {
      // Opening a saved view must not put its historical references into a draft.
      directories.set(directory, new Set(references.map((item) => item.id)));
      return;
    }
    const fresh = references.filter((item) => !delivered!.has(item.id));
    fresh.forEach((item) => delivered!.add(item.id));
    if (!fresh.length) return;
    const selected = (JSON.parse(selectedReferenceKey) as NativeGeometryReference[]).filter(
      (item) => fresh.some((candidate) => candidate.id === item.id)
    );
    const latestTime = Math.max(...fresh.map((item) => item.created_at));
    void insertReferences(
      selected.length ? selected : fresh.filter((item) => latestTime - item.created_at < 0.5)
    );
  }, [directory, referenceKey, selectedReferenceKey, insertReferences]);

  const command = useCallback(
    async (
      action: Exclude<Parameters<NativeGeometryAPI['command']>[1]['action'], 'workspace_mode' | 'open_job_result' | 'open_discrete_view'>
    ) => {
      const api = window.electron?.geometry;
      if (!api) return;
      setBusy(true);
      try {
        const result = await api.command(directory, { action });
        if (!result.ok) console.warn('Native geometry command failed.');
      } catch {
        console.warn('Native geometry command failed.');
      } finally {
        setBusy(false);
      }
    },
    [directory]
  );

  const controls = [
    {
      action: 'reference',
      icon: MessageSquarePlus,
      label: text('引用选择到对话', 'Reference selection in chat'),
    },
    {
      action: 'hide_selected_faces',
      icon: EyeOff,
      label: text('隐藏选择的面', 'Hide selected faces'),
    },
    {
      action: 'show_hidden_faces',
      icon: Undo2,
      label: text('恢复隐藏的面', 'Restore hidden faces'),
    },
    { action: 'show_all', icon: Eye, label: text('全部显示', 'Show all') },
    { action: 'fit', icon: Focus, label: text('适应视图', 'Fit to view') },
    { action: 'refresh_view', icon: RefreshCw, label: text('刷新模型视图', 'Refresh model view') },
  ] as const;

  return (
    <section
      className="flex h-full min-h-0 min-w-0 flex-1 flex-col overflow-hidden"
      aria-label={text('原生几何工作区', 'Native geometry workspace')}
    >
      <div
        className={
          viewportControls
            ? 'sr-only'
            : 'flex h-9 shrink-0 items-center justify-between gap-2 border-b border-border-primary bg-background-secondary/45 px-2.5'
        }
      >
        <HintTooltip content={title} side="bottom">
          <div
            className="flex min-w-0 flex-1 items-center gap-1.5 text-xs text-text-secondary"
            role="status"
            aria-live="polite"
          >
            {(active || recovering) && (
              <LoaderCircle className="h-3.5 w-3.5 shrink-0 animate-spin text-accent" />
            )}
            <span className={active || recovering || !nativeReady ? 'truncate' : 'sr-only'}>
              {capacityWait || recoveryPhase === 'capacity'
                ? intl.formatMessage(hostMessages.capacityTitle)
                : recovering
                  ? text('恢复视图中', 'Restoring view')
                  : active
                    ? latestCheckpoint?.label || text('建模中', 'Modeling')
                    : state.task?.status === 'failed' || engineError
                      ? text('待修复', 'Needs repair')
                      : state.task?.status === 'cancelled'
                        ? text('已取消', 'Cancelled')
                        : text('原生模型已就绪', 'Native model ready')}
            </span>
          </div>
        </HintTooltip>
        {!viewportControls && (
          <div
            className="flex shrink-0 items-center gap-0.5"
            role="toolbar"
            aria-label={text('几何操作', 'Geometry controls')}
          >
            {controls.map(({ action, icon: Icon, label }, index) => (
              <div key={action} className="flex items-center">
                <HintTooltip content={label} side="bottom">
                  <Button
                    variant="ghost"
                    size="xs"
                    className="h-7 w-7 rounded-md px-0 text-text-secondary hover:text-text-primary"
                    aria-label={label}
                    disabled={!nativeReady || busy}
                    onClick={() => void command(action)}
                  >
                    <Icon className="h-3.5 w-3.5" />
                  </Button>
                </HintTooltip>
                {(index === 0 || index === 3) && (
                  <span className="mx-1 h-3.5 w-px bg-border-primary" aria-hidden="true" />
                )}
              </div>
            ))}
          </div>
        )}
      </div>
      {referenceError && (
        <p
          className="shrink-0 border-b border-border-danger/25 bg-background-danger/10 px-3 py-1.5 text-xs text-text-danger"
          role="alert"
        >
          {text(
            '引用未能绑定到当前模型，请重新选择后再试。',
            'The reference could not be bound to the current model. Select it again and retry.'
          )}
        </p>
      )}
      <div
        ref={slotRef}
        data-native-geometry-slot
        data-native-host-ready={String(nativeReady && Boolean(currentHost?.ready))}
        data-native-workspace-mode={state.workspace?.mode ?? 'pre'}
        className="relative min-h-0 w-full flex-1 overflow-hidden bg-background-primary"
        aria-label={text('原生模型、结果及工程树', 'Native model, results and engineering tree')}
      >
        {nativeBusy && !engineError ? (
          <div
            className="flex h-full min-h-0 items-center justify-center px-6"
            data-testid="native-task-background-status"
          >
            <div className="w-full max-w-sm rounded-2xl border border-border-primary bg-surface-raised p-5 text-sm text-text-secondary shadow-sm">
              <div className="flex items-center gap-2.5 font-medium text-text-primary">
                <LoaderCircle className="h-4 w-4 shrink-0 animate-spin text-accent" />
                <span className="truncate">{state.task?.title || title}</span>
              </div>
              <p className="mt-2.5 text-xs text-text-secondary">
                {phaseLabel ||
                  latestCheckpoint?.label ||
                  text('执行原生建模', 'Running native modeling')}
              </p>
              <div className="mt-2 flex items-center gap-3 text-xs tabular-nums text-text-tertiary">
                {phaseCount && <span>{phaseCount}</span>}
                {taskElapsed !== null && (
                  <span>
                    {text('已用时', 'Elapsed')} {Math.floor(taskElapsed / 60)}:
                    {String(taskElapsed % 60).padStart(2, '0')}
                  </span>
                )}
              </div>
              <p className="mt-3 border-t border-border-primary pt-3 text-xs text-text-tertiary">
                {text(
                  '可切换到其他对话，任务会继续执行。',
                  'You can switch conversations while this task continues.'
                )}
              </p>
            </div>
          </div>
        ) : (
          (!nativeReady || !currentHost?.ready) && (
            <div className="flex h-full min-h-0 flex-col items-center justify-center px-6 text-center">
              <div className="flex max-w-sm flex-col items-center gap-3 rounded-2xl border border-border-primary bg-surface-raised/80 px-6 py-5 text-xs text-text-secondary shadow-sm">
                <p className="leading-relaxed">
                  {(() => {
                    const statusMessage =
                      publicationPending && !recovering
                        ? intl.formatMessage({
                            id: 'nativeGeometry.publicationPending',
                            defaultMessage:
                              'The model is saved. Restore the view when you are ready to display it.',
                          })
                        : capacityWait || recoveryPhase === 'capacity'
                          ? intl.formatMessage(hostMessages.capacityBody)
                          : nativeReady
                            ? intl.formatMessage(
                                currentHost?.failed ? hostMessages.failed : hostMessages.connecting
                              )
                            : recovering || state.engine?.status === 'starting'
                              ? text('正在打开已保存的原生模型…', 'Opening the saved native model…')
                              : engineError
                                ? intl.formatMessage({
                                    id: 'nativeGeometry.startFailed',
                                    defaultMessage: 'The native modeling view could not start.',
                                  })
                                : recoveryPhase === 'failed'
                                  ? text(
                                      '原生模型视图恢复失败，已保存的模型仍保留。',
                                      'The native view could not be restored. Your saved model is retained.'
                                    )
                                  : active
                                    ? text('正在准备原生建模视图…', 'Preparing the native modeling view…')
                                    : text(
                                        '原生视图尚未连接，可继续在对话中恢复。',
                                        'The native view is not connected. Continue in chat to restore it.'
                                      );
                    return (
                      <span
                        className={
                          hasRunningEllipsis(statusMessage) ? 'pc-text-shimmer max-w-full' : undefined
                        }
                      >
                        {statusMessage}
                      </span>
                    );
                  })()}
                </p>
                {nativeReady && currentHost?.error && (
                  <p
                    role="alert"
                    className="max-w-full whitespace-pre-wrap break-words rounded-lg border border-border-danger/25 bg-background-danger/10 px-3 py-2 text-text-danger"
                  >
                    {currentHost.error}
                  </p>
                )}
                {nativeReady && (
                  <Button variant="outline" size="sm" onClick={() => refreshHostRef.current?.()}>
                    {intl.formatMessage({
                      id: 'nativeGeometry.retryHost',
                      defaultMessage: 'Retry view connection',
                    })}
                  </Button>
                )}
                {(engineError || recoveryError) && !recovering && (
                  <p
                    role="alert"
                    className="max-w-full whitespace-pre-wrap break-words rounded-lg border border-border-danger/25 bg-background-danger/10 px-3 py-2 text-text-danger"
                  >
                    {recoveryError || state.engine?.error || state.summary}
                  </p>
                )}
                {(persistedDocument || engineError) && !recovering && (
                  <Button variant="outline" size="sm" onClick={restoreDocument}>
                    {engineError
                      ? intl.formatMessage({
                          id: 'nativeGeometry.retryStart',
                          defaultMessage: 'Retry startup',
                        })
                      : text(
                          recoveryPhase === 'failed' || engineError ? '重试恢复' : '恢复原生视图',
                          recoveryPhase === 'failed' || engineError
                            ? 'Retry restore'
                            : 'Restore native view'
                        )}
                  </Button>
                )}
              </div>
            </div>
          )
        )}
      </div>
    </section>
  );
}
