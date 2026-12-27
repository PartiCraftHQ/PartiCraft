import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { defineMessages, useIntl } from '../../i18n';
import { AppEvents } from '../../constants/events';
import type {
  CadAppliedDataset,
  CadDiscretizationPreview,
  CadDisplay,
  CadDocument,
  CadLiveStatus,
  CadRequest,
  CadSelection,
  CadViewRequest,
  CadViewTarget,
} from '../../geometry/precisionCad';
import {
  markCadInteraction,
  resolveCadTarget,
  takeCadViewRequest,
  VIEW_REQUEST_COLD_START_GRACE_MS,
} from './cadViewRequests';
import { hydrateBinaryViews } from '../../geometry/frameViews';
import { toastError } from '../../toasts';
import type { NativeCADReference } from '../../geometry/types';
import type { CadEntityInspection } from './cadEntityStats';
import { rigidPreview } from './rigidPreview';
import { resolveFeaturePhase } from './ModelTreeIcons';
import {
  PrecisionCadViewport,
  type PrecisionCadDocumentVersion,
  type PrecisionCadLayerControls,
} from './PrecisionCadViewport';
import { CadDocumentStore, type CadDocumentMeta } from './cadDocumentStore';
import { PrecisionCadModelTree } from './PrecisionCadModelTree';
import { datasetPath, hasGridTopology, type PrecisionCadLayers } from './PrecisionCadPreprocessing';
import {
  normalizeManifestPath,
  previewKey,
  previewUnavailable,
  resolvePreview,
  SOLVER_INPUT_DOCUMENT_ID,
  type Discretization,
} from './discretePreview';

const messages = defineMessages({
  revisionUnavailable: { id: 'precisionCad.revisionUnavailable', defaultMessage: 'Model revision unavailable.' },
  numberedFace: { id: 'precisionCad.numberedFace', defaultMessage: 'Face {number}' },
  top: { id: 'precisionCad.top', defaultMessage: 'Top' },
  bottom: { id: 'precisionCad.bottom', defaultMessage: 'Bottom' },
  left: { id: 'precisionCad.left', defaultMessage: 'Left' },
  right: { id: 'precisionCad.right', defaultMessage: 'Right' },
  front: { id: 'precisionCad.front', defaultMessage: 'Front' },
  back: { id: 'precisionCad.back', defaultMessage: 'Back' },
  hole: { id: 'precisionCad.hole', defaultMessage: 'Hole wall' },
});

const STAGE_PLAYBACK_INTERVAL_MS = 260;
const MAX_STAGE_CATCHUP_STEPS = 6;

const faceLabels = new Map(
  Object.entries({
    top: messages.top,
    bottom: messages.bottom,
    left: messages.left,
    right: messages.right,
    front: messages.front,
    back: messages.back,
    hole: messages.hole,
  })
);

type ViewerRequest = Extract<
  CadRequest,
  {
    action:
      | 'workspace_state'
      | 'get_document'
      | 'get_selection'
      | 'select_face'
      | 'get_discretization_preview'
      | 'get_discretization_layer';
  }
> & { validation_id?: string };

class CadRequestCancelledError extends Error {
  readonly cancelled = true;
  readonly code = 'viewer_cancelled';
  constructor(message = '视图请求已取消。') {
    super(message);
    this.name = 'CadRequestCancelledError';
  }
}

function isCancelledCadError(cause: unknown): boolean {
  if (!cause || typeof cause !== 'object') return false;
  if (cause instanceof CadRequestCancelledError) return true;
  const candidate = cause as {
    cancelled?: unknown;
    code?: unknown;
    error?: { code?: unknown };
  };
  return (
    candidate.cancelled === true ||
    candidate.code === 'viewer_cancelled' ||
    candidate.error?.code === 'viewer_cancelled'
  );
}

function previewHasSolid(preview: CadDiscretizationPreview): boolean {
  if ((preview.phases?.solid?.total_particles ?? 0) > 0) return true;
  if ((preview.phases?.solid?.particles_mm?.length ?? 0) > 0) return true;
  if ((preview.phases?.solid?.positions_m?.length ?? 0) > 0) return true;
  const fluidCount =
    preview.phases?.fluid?.total_particles ?? preview.phases?.fluid?.particles_mm?.length ?? 0;
  return fluidCount === 0 && ((preview.total_particles ?? 0) > 0 || (preview.particles_mm?.length ?? 0) > 0);
}

function previewHasFluid(preview: CadDiscretizationPreview): boolean {
  return Boolean(
    (preview.phases?.fluid?.total_particles ?? 0) > 0 ||
      (preview.phases?.fluid?.particles_mm?.length ?? 0) > 0 ||
      (preview.phases?.fluid?.positions_m?.length ?? 0) > 0
  );
}

class WorkspaceBusyError extends Error {}

function busyReadDelay(attempt: number) {
  return Math.min(5000, 280 * 2 ** (attempt - 1));
}

const MAX_PENDING_VIEW_POLLS = 4;

type UserLayerPreferences = {
  showDomain?: boolean;
  showGrid?: boolean;
  showSolidParticles?: boolean;
  showFluidParticles?: boolean;
};

type PrecisionCadPanelProps = {
  directory: string;
  sessionId: string;
  onRendered?: (version: PrecisionCadDocumentVersion | null) => void;
  modelingActive?: boolean;
  modelingHint?: string;
  cadViewRequest?: CadViewTarget | null;
  onCadViewHandled?: () => void;
  discreteViewRequest?: { identity: string; layer: 'grid' | 'particles'; nonce?: number } | null;
  onDiscreteViewHandled?: () => void;
  viewActive?: boolean;
};

// Workspace changes must also discard in-flight previews, selections and pending requests.
export function PrecisionCadPanel(props: PrecisionCadPanelProps) {
  return <WorkspaceCadPanel key={JSON.stringify([props.directory, props.sessionId])} {...props} />;
}

function WorkspaceCadPanel({
  directory,
  sessionId,
  onRendered,
  modelingActive = false,
  cadViewRequest = null,
  onCadViewHandled,
  discreteViewRequest = null,
  onDiscreteViewHandled,
  viewActive = true,
}: PrecisionCadPanelProps) {
  const intl = useIntl();
  const revisionUnavailable = intl.formatMessage(messages.revisionUnavailable);
  const isZh = (intl.locale ?? '').toLowerCase().startsWith('zh');
  const documentStoreRef = useRef<CadDocumentStore | null>(null);
  if (!documentStoreRef.current) {
    documentStoreRef.current = new CadDocumentStore();
  }
  const [documents, setDocuments] = useState<CadDocument[]>([]);
  const [displayMeta, setDisplayMeta] = useState<CadDocumentMeta | null>(null);
  const [selection, setSelection] = useState<CadSelection | null>(null);
  const [datasets, setDatasets] = useState<CadAppliedDataset[]>([]);
  const [liveStatus, setLiveStatus] = useState<CadLiveStatus | null>(null);
  const [replayingStages, setReplayingStages] = useState(false);
  const [layers, setLayers] = useState<(PrecisionCadLayers & { key: string }) | null>(null);
  const [layerBufferGeneration, setLayerBufferGeneration] = useState(0);
  const [selectedPreviewKey, setSelectedPreviewKey] = useState('');
  const [showBody, setShowBody] = useState(true);
  const [wireframe, setWireframe] = useState(false);
  const [sectionRequest, setSectionRequest] = useState<{ enabled: boolean }>();
  const pendingCad = useRef<CadViewTarget | null>(null);
  const lastCadLink = useRef<CadViewTarget | null>(null);
  const pinnedRevision = useRef<number | undefined>(undefined);
  const [hiddenBodyIds, setHiddenBodyIds] = useState<Set<string>>(() => new Set());
  const [hiddenFaceIds, setHiddenFaceIds] = useState<Set<string>>(() => new Set());
  const [highlightedEntityId, setHighlightedEntityId] = useState<string | null>(null);
  const [highlightedBodyKeys, setHighlightedBodyKeys] = useState<Set<string>>(() => new Set());
  const [inspectBodyRequest, setInspectBodyRequest] = useState<{
    bodyKey: string;
    nonce: number;
  } | null>(null);
  const [fitSignal, setFitSignal] = useState(0);
  const [layersReloadNonce, setLayersReloadNonce] = useState(0);
  const [pendingRequest, setPendingRequest] = useState<(CadViewRequest & { validation_id?: string }) | null>(null);
  const [error, setError] = useState('');
  const [refreshError, setRefreshError] = useState('');
  const [metadataError, setMetadataError] = useState('');
  const [busyReads, setBusyReads] = useState(0);
  const refreshQueued = useRef(false);
  const pinnedDataset = useRef('');
  const pinnedDocument = useRef('');
  const [working, setWorking] = useState(false);
  const [documentVisible, setDocumentVisible] = useState(
    () => typeof document === 'undefined' || document.visibilityState !== 'hidden'
  );
  const viewActiveRef = useRef(viewActive);
  viewActiveRef.current = viewActive;
  const documentVisibleRef = useRef(documentVisible);
  documentVisibleRef.current = documentVisible;
  const active = useRef<CadDisplay | null>(null);
  const knownDocIds = useRef<Set<string>>(new Set());
  const mountedRef = useRef(true);
  const retiredViewNonces = useRef(new Set<string>());
  const latestViewTime = useRef(Date.now() - VIEW_REQUEST_COLD_START_GRACE_MS);
  const pendingViewRequestRef = useRef<CadViewRequest | null>(null);
  const prefsKey = useRef('');
  const savedPrefs = useRef(new Map<string, UserLayerPreferences>());
  const pendingManifestKey = useRef('');
  const failedManifest = useRef('');
  const userLayerPrefsRef = useRef<UserLayerPreferences>({});
  const modelingActiveRef = useRef(modelingActive);
  modelingActiveRef.current = modelingActive;
  const liveRunningRef = useRef(false);
  const inFlight = useRef<Promise<void> | null>(null);
  const interactiveAction = useRef(false);
  const selectionGenerationRef = useRef(0);
  const activeLink = useRef<PrecisionCadPanelProps['discreteViewRequest']>(null);
  const lastLink = useRef<PrecisionCadPanelProps['discreteViewRequest']>(null);
  const prepared = useRef<{ key: string; preview: CadDiscretizationPreview; layer?: 'grid' | 'particles' } | null>(null);
  const pendingPolls = useRef(0);
  const wakeLinkRetry = useRef<(() => void) | null>(null);
  const cancelView = useCallback(() => {
    wakeLinkRetry.current?.();
    activeLink.current = null;
    prepared.current = null;
    const pending = pendingViewRequestRef.current;
    if (pending) retiredViewNonces.current.add(pending.nonce);
    pendingViewRequestRef.current = null;
    setPendingRequest(null);
    pendingManifestKey.current = '';
  }, []);
  const request = useCallback(
    async (value: ViewerRequest) => {
      const reply = await window.electron.precisionCad.request(directory, sessionId, value);
      if ('cancelled' in reply && reply.cancelled === true) {
        throw new CadRequestCancelledError(
          !reply.ok ? reply.error.message : undefined
        );
      }
      if (!reply.ok) {
        if (reply.error.code === 'viewer_cancelled') {
          throw new CadRequestCancelledError(reply.error.message);
        }
        if (reply.error.code === 'workspace_busy') throw new WorkspaceBusyError(reply.error.message);
        throw new Error(reply.error.message);
      }
      if (value.validation_id) {
        const payload = 'preview' in reply.result ? reply.result.preview :
          'discretization_layer' in reply.result ? reply.result.discretization_layer : null;
        if (payload && 'validation_id' in payload && payload.validation_id !== value.validation_id) {
          throw new Error(previewUnavailable(isZh));
        }
      }
      const hydrated = hydrateBinaryViews(reply);
      if (!hydrated.ok) {
        if (hydrated.error.code === 'viewer_cancelled') {
          throw new CadRequestCancelledError(hydrated.error.message);
        }
        throw new Error(hydrated.error.message);
      }
      return hydrated.result;
    },
    [directory, sessionId, isZh]
  );

  useEffect(() => {
    mountedRef.current = true;
    const store = documentStoreRef.current;
    return () => {
      mountedRef.current = false;
      wakeLinkRetry.current?.();
      selectionGenerationRef.current++;
      active.current = null;
      store?.clear();
      window.electron?.precisionCad?.cancelDocument?.();
    };
  }, [directory, sessionId]);

  const updateSelection = useCallback((next: CadSelection | null) => {
    setSelection((previous) =>
      next?.document_id === previous?.document_id &&
      next?.expected_revision === previous?.expected_revision &&
      next?.face_id === previous?.face_id
        ? previous
        : next
    );
  }, []);

  const publish = useCallback(
    (model: CadDisplay | null, refit = false) => {
      const previous = active.current?.document;
      if (previous && (previous.id !== model?.document.id || previous.revision !== model.document.revision)) {
        pinnedDataset.current = '';
        cancelView();
      }
      active.current = model;
      const meta = documentStoreRef.current!.publish(model);
      setDisplayMeta(meta);
      updateSelection(null);
      setLayers(null);
      setLayerBufferGeneration((n) => n + 1);
      setLayersReloadNonce((n) => n + 1);
      setSelectedPreviewKey(pinnedDataset.current);
      setShowBody(true);
      setWireframe(false);
      setHiddenBodyIds(new Set());
      setHiddenFaceIds(new Set());
      setHighlightedEntityId(null);
      setHighlightedBodyKeys(new Set());
      setInspectBodyRequest(null);
      if (refit) setFitSignal((n) => n + 1);
    },
    [cancelView, updateSelection]
  );

  const acceptViewRequest = useCallback((incoming?: CadViewRequest | null) => {
    if (incoming?.render_mode !== undefined) return;
    const pending = pendingViewRequestRef.current;
    if (
      typeof incoming?.nonce === 'string' &&
      incoming.nonce.trim() &&
      incoming.nonce !== pending?.nonce &&
      !retiredViewNonces.current.has(incoming.nonce)
    ) {
      const time = incoming.created_at_ms;
      if (typeof time === 'number' && time < latestViewTime.current) {
        retiredViewNonces.current.add(incoming.nonce);
        return;
      }
      if (typeof time === 'number') latestViewTime.current = time;
      cancelView();
      pendingPolls.current = 0;
      pendingViewRequestRef.current = incoming;
      setPendingRequest(incoming);
    }
  }, [cancelView]);

  const refresh = useCallback(async () => {
    const generation = selectionGenerationRef.current;
    const result = await request({ action: 'workspace_state' });
    if (!('documents' in result) || selectionGenerationRef.current !== generation) return;
    const status = result.live_status;
    const nextLive = status?.status === 'running' && !modelingActiveRef.current &&
      (!status.updated_at || !(Date.parse(status.updated_at) >= Date.now() - 60_000))
      ? null : status ?? null;
    liveRunningRef.current = nextLive?.status === 'running';
    setLiveStatus(nextLive);
    const previous = active.current?.document;
    const known = knownDocIds.current;
    const added = known.size > 0 ? result.documents.filter(({ id }) => !known.has(id)) : [];
    knownDocIds.current = new Set(result.documents.map(({ id }) => id));
    if (viewActiveRef.current && !activeLink.current && !pendingCad.current) {
      pendingCad.current = takeCadViewRequest(sessionId, result.view_request, result.documents);
    }
    const target = pendingCad.current;
    const head = target
      ? resolveCadTarget(result.documents, target, previous?.id)
      : result.documents.find(({ id }) => id === pinnedDocument.current) ??
        added[added.length - 1] ??
        result.documents.find(({ id }) => id === previous?.id) ??
        result.documents[result.documents.length - 1];
    if (target && (!head || (target.revision !== undefined && target.revision > head.revision))) {
      pendingCad.current = null;
      setError(revisionUnavailable);
      return;
    }
    // A render-only command changes the style of the model already on screen.
    const keepRevision = !target?.name && !target?.documentId && head?.id === pinnedDocument.current;
    const revision = target?.revision ?? (keepRevision ? pinnedRevision.current : undefined);
    const next = head && { id: head.id, revision: revision ?? head.revision };
    if (next && (next.id !== previous?.id || next.revision !== previous.revision)) {
      const sameDocUpdated = previous?.id === next.id;
      const liveContext = modelingActiveRef.current || (liveRunningRef.current &&
        nextLive?.document_id === next.id && nextLive.revision === next.revision);
      let revisionsToPlay: number[] = [next.revision];
      if (!target && sameDocUpdated && liveContext && next.revision > previous.revision + 1) {
        const startRev = Math.max(previous.revision + 1, next.revision - MAX_STAGE_CATCHUP_STEPS + 1);
        revisionsToPlay = Array.from(
          { length: next.revision - startRev + 1 },
          (_, idx) => startRev + idx
        );
      } else if (
        !target &&
        !sameDocUpdated &&
        modelingActiveRef.current &&
        next.revision > 1
      ) {
        const startRev = Math.max(1, next.revision - MAX_STAGE_CATCHUP_STEPS + 1);
        revisionsToPlay = Array.from(
          { length: next.revision - startRev + 1 },
          (_, idx) => startRev + idx
        );
      }

      if (revisionsToPlay.length === 1) {
        const model = await request({ action: 'get_document', document_id: next.id, revision: next.revision });
        if (
          'document' in model &&
          mountedRef.current &&
          selectionGenerationRef.current === generation
        ) {
          publish(model, Boolean(sameDocUpdated && liveContext));
        }
      } else {
        setReplayingStages(true);
        try {
          for (let idx = 0; idx < revisionsToPlay.length; idx += 1) {
            if (!mountedRef.current || selectionGenerationRef.current !== generation) break;
            if (idx > 0) {
              await new Promise<void>((resolve) =>
                window.setTimeout(resolve, STAGE_PLAYBACK_INTERVAL_MS)
              );
              if (!mountedRef.current || selectionGenerationRef.current !== generation) break;
            }
            const rev = revisionsToPlay[idx];
            const model = await request({ action: 'get_document', document_id: next.id, revision: rev });
            if (
              'document' in model &&
              mountedRef.current &&
              selectionGenerationRef.current === generation
            ) {
              publish(model, idx > 0 || sameDocUpdated);
            }
          }
        } finally {
          if (mountedRef.current && selectionGenerationRef.current === generation) {
            setReplayingStages(false);
          }
        }
      }
    } else if (!next && previous && selectionGenerationRef.current === generation) {
      publish(null);
    }
    if (!mountedRef.current || selectionGenerationRef.current !== generation) return;
    if (target && next && head && pendingCad.current === target && viewActiveRef.current &&
        active.current?.document.id === next.id && active.current.document.revision === next.revision) {
      pendingCad.current = null;
      pinnedDocument.current = next.id;
      // Keep historical revisions stable across focus/poll, but follow new work at the head.
      pinnedRevision.current = next.revision < head.revision ? next.revision : undefined;
      setShowBody(true);
      if (target.mode) {
        setWireframe(target.mode === 'wireframe');
        setSectionRequest({ enabled: target.mode === 'section' });
      }
      setFitSignal((n) => n + 1);
      setError('');
    }
    if (!target && !activeLink.current && viewActiveRef.current) acceptViewRequest(result.view_request);
    const selected = result.selection;
    const current = active.current?.document;
    setDocuments(
      result.documents.map((document) => (current?.id === document.id ? current : document))
    );
    setDatasets(result.datasets ?? []);
    if (pendingViewRequestRef.current && (!pendingManifestKey.current || failedManifest.current) &&
        ++pendingPolls.current > MAX_PENDING_VIEW_POLLS) {
      cancelView();
      setError(previewUnavailable(isZh));
    }
    const pendingTarget = normalizeManifestPath(pendingViewRequestRef.current?.manifest_path);
    if (
      failedManifest.current &&
      (pendingViewRequestRef.current || (!modelingActiveRef.current && !liveRunningRef.current)) &&
      (!pendingTarget || pendingTarget === failedManifest.current)
    ) {
      setLayersReloadNonce((n) => n + 1);
    }
    updateSelection(
      selected?.document_id === current?.id && selected?.expected_revision === current?.revision
        ? (selected ?? null)
        : null
    );
  }, [acceptViewRequest, cancelView, isZh, publish, request, revisionUnavailable, sessionId, updateSelection]);

  const run = useCallback(async (work: () => Promise<void>, interactive = true, queue = false) => {
    if (interactive ? interactiveAction.current : inFlight.current && !queue) return;
    const background = work === refresh;
    if (background && refreshQueued.current) return;
    if (background) refreshQueued.current = true;
    if (interactive) {
      interactiveAction.current = true;
      setWorking(true);
    }
    const operation = (inFlight.current ?? Promise.resolve())
      .then(() => {
        if (background) refreshQueued.current = false;
        if (!mountedRef.current || (background && (!viewActiveRef.current || !documentVisibleRef.current))) return;
        return work();
      })
      .then(() => {
        if (interactive) setError('');
        if (background) {
          setBusyReads(0);
          setRefreshError('');
        }
      })
      .catch((cause: unknown) => {
        if (isCancelledCadError(cause) || !mountedRef.current) return;
        if (background && cause instanceof WorkspaceBusyError) {
          setBusyReads((count) => count + 1);
          return;
        }
        if (background) setBusyReads(0);
        const message = cause instanceof Error ? cause.message : String(cause);
        if (background) setRefreshError(message);
        else setError(message);
      });
    inFlight.current = operation;
    await operation;
    if (inFlight.current === operation) inFlight.current = null;
    if (interactive) {
      interactiveAction.current = false;
      setWorking(false);
    }
  }, [refresh]);

  // Retry only read-only refreshes. The normal live timer pauses during contention.
  useEffect(() => {
    if (!busyReads || !viewActive || !documentVisible) return;
    const timer = window.setTimeout(() => void run(refresh, false, true),
      busyReadDelay(busyReads));
    return () => window.clearTimeout(timer);
  }, [busyReads, documentVisible, refresh, run, viewActive]);

  useEffect(() => {
    if (!cadViewRequest) {
      lastCadLink.current = null;
      return;
    }
    if (!viewActive || lastCadLink.current === cadViewRequest) return;
    lastCadLink.current = cadViewRequest;
    cancelView();
    pendingCad.current = cadViewRequest;
    latestViewTime.current = Math.max(latestViewTime.current, Date.now());
    selectionGenerationRef.current++;
    setReplayingStages(false);
    window.electron.precisionCad.cancelDocument?.();
    onCadViewHandled?.();
    void run(refresh, false, true);
  }, [cadViewRequest, cancelView, onCadViewHandled, refresh, run, viewActive]);

  const manualCadView = useCallback(() => {
    markCadInteraction(sessionId);
    if (pendingCad.current) {
      pendingCad.current = null;
      selectionGenerationRef.current++;
    }
  }, [sessionId]);

  useEffect(() => {
    knownDocIds.current = new Set();
    if (viewActiveRef.current && document.visibilityState !== 'hidden') {
      void run(refresh, false);
    }
    let deferred = 0;
    function toolLifecycle(event: Event) {
      if ((event as CustomEvent<{ sessionId: string }>).detail?.sessionId !== sessionId) return;
      if (!viewActiveRef.current || document.visibilityState === 'hidden') return;
      window.clearTimeout(deferred);
      deferred = window.setTimeout(() => void run(refresh, false, true), 40);
    }
    const onVisible = () => {
      const visible = document.visibilityState !== 'hidden';
      documentVisibleRef.current = visible;
      setDocumentVisible(visible);
      if (visible && viewActiveRef.current) {
        void run(refresh, false, true);
      }
    };
    const onFocus = () => {
      if (viewActiveRef.current && document.visibilityState !== 'hidden') {
        void run(refresh, false, true);
      }
    };
    window.addEventListener(AppEvents.SESSION_TOOL_STARTED, toolLifecycle);
    window.addEventListener(AppEvents.SESSION_TOOL_COMPLETED, toolLifecycle);
    document.addEventListener('visibilitychange', onVisible);
    window.addEventListener('focus', onFocus);
    return () => {
      window.clearTimeout(deferred);
      window.removeEventListener(AppEvents.SESSION_TOOL_STARTED, toolLifecycle);
      window.removeEventListener(AppEvents.SESSION_TOOL_COMPLETED, toolLifecycle);
      document.removeEventListener('visibilitychange', onVisible);
      window.removeEventListener('focus', onFocus);
    };
  }, [refresh, run, sessionId]);

  const wasViewActiveRef = useRef(viewActive);
  useEffect(() => {
    const becameActive = viewActive && !wasViewActiveRef.current;
    wasViewActiveRef.current = viewActive;
    if (becameActive && document.visibilityState !== 'hidden') {
      void run(refresh, false, true);
    }
  }, [refresh, run, viewActive]);

  const isLiveRunning = Boolean(modelingActive || liveStatus?.status === 'running' || replayingStages);
  useEffect(() => {
    if (busyReads || !viewActive || !documentVisible) return undefined;
    if (!modelingActive && liveStatus?.status !== 'running') return undefined;
    const fastTimer = window.setInterval(() => void run(refresh, false), 280);
    return () => window.clearInterval(fastTimer);
  }, [busyReads, documentVisible, liveStatus?.status, modelingActive, refresh, run, viewActive]);

  function selectFace(faceId: string | null) {
    const document = active.current?.document;
    if (!document) return;
    void run(async () => {
      if (active.current?.document !== document) return;
      const result = await request({
        action: 'select_face',
        document_id: document.id,
        expected_revision: document.revision,
        face_id: faceId,
      });
      if ('selection' in result) updateSelection(result.selection);
    });
  }

function hasFormalValidationId(dataset?: CadAppliedDataset | null): dataset is Discretization {
  if (!dataset || dataset.kind !== 'discretization') return false;
  const id = dataset.validation_id?.trim();
  return Boolean(id && !id.startsWith('unified-input-'));
}

  const model = displayMeta?.document;
  const modelDatasets = useMemo(
    () =>
      datasets.filter(
        ({ document_id, revision }) =>
          (model && document_id === model.id && revision === model.revision) ||
          document_id === SOLVER_INPUT_DOCUMENT_ID
      ),
    [datasets, model]
  );
  const seenPreviewKeys = useRef<Set<string>>(new Set());
  const selectedPreviewKeyRef = useRef(selectedPreviewKey);
  selectedPreviewKeyRef.current = selectedPreviewKey;
  useEffect(() => {
    const discDatasets = modelDatasets.filter((ds) => ds.kind === 'discretization');
    const seen = seenPreviewKeys.current;
    seenPreviewKeys.current = new Set(discDatasets.map(previewKey));
    if (pendingViewRequestRef.current?.manifest_path !== undefined || activeLink.current || prepared.current) {
      return; // Explicit selection takes precedence over newly discovered datasets.
    }
    const currentKey = selectedPreviewKeyRef.current || pinnedDataset.current;
    const currentDataset = discDatasets.find((ds) => previewKey(ds) === currentKey);
    const added = discDatasets.filter((ds) => ds.manifest_path && !seen.has(previewKey(ds))).reverse();
    const formal = added.filter(hasFormalValidationId);
    const upgradedFormal = formal.find((ds) => ds.particle_count > 0) ?? formal[0];
    if (upgradedFormal && (!currentDataset || !hasFormalValidationId(currentDataset))) {
      pinnedDataset.current = '';
      setSelectedPreviewKey(previewKey(upgradedFormal));
      return;
    }
    if (seenPreviewKeys.current.has(pinnedDataset.current)) {
      setSelectedPreviewKey(pinnedDataset.current);
      return;
    }
    pinnedDataset.current = '';
    const chosen = added.find((ds) => ds.particle_count > 0) ?? added[0];
    if (chosen) setSelectedPreviewKey(previewKey(chosen));
  }, [modelDatasets]);

  const activeDataset = useMemo(() => {
    const reversed = [...modelDatasets].reverse();
    const selected = reversed.find((ds) => ds.kind === 'discretization' && previewKey(ds) === selectedPreviewKey);
    if (selected) return selected;
    return (
      reversed.find(
        (ds) => hasFormalValidationId(ds) && (ds.particle_count ?? 0) > 0
      ) ??
      reversed.find(hasFormalValidationId) ??
      reversed.find(
        (ds) => ds.kind === 'discretization' && (ds.particle_count ?? 0) > 0
      ) ??
      reversed.find((ds) => ds.kind === 'discretization') ??
      modelDatasets[0] ??
      null
    );
  }, [modelDatasets, selectedPreviewKey]);
  const activeDatasetPath = activeDataset ? datasetPath(activeDataset) : '';
  // The model tree accepts paths only. Give it the selected validation for that path.
  const treeDatasets = useMemo(() => modelDatasets.filter((ds) =>
    ds === activeDataset || ds.kind !== 'discretization' || datasetPath(ds) !== activeDatasetPath
  ), [activeDataset, activeDatasetPath, modelDatasets]);
  const activePreviewKey = activeDataset?.kind === 'discretization' ? previewKey(activeDataset) : '';
  const activeManifestPath =
    activeDataset?.kind === 'discretization' ? activeDataset.manifest_path : '';
  const activeDatasetDocId = activeDataset?.document_id ?? '';
  const activeDatasetRevision = activeDataset?.revision ?? 0;

  const validationId = activeDataset?.kind === 'discretization' ? activeDataset.validation_id : undefined;
  // Independent solver inputs have no CAD revision binding. Never carry an
  // overlay preference for one CAD revision into another. Legacy revisioned
  // previews without a validation id keep their existing same-path preferences.
  const preferenceKey = activeDatasetDocId === SOLVER_INPUT_DOCUMENT_ID &&
    (activeDatasetRevision === 0 || validationId)
    ? JSON.stringify([activePreviewKey, model?.id, model?.revision])
    : activePreviewKey;
  const currentLayers = layers?.key === activePreviewKey ? layers : null;

  useEffect(() => {
    if (!viewActive) {
      pendingCad.current = null;
      cancelView();
    }
  }, [cancelView, viewActive]);

  // Idle workspaces do not poll. A missing manifest must not leave a request pending forever.
  useEffect(() => {
    if (!pendingRequest) return;
    const timer = window.setTimeout(() => {
      if (pendingRequest !== pendingViewRequestRef.current) return;
      cancelView();
      setError(previewUnavailable(isZh));
    }, 30_000);
    return () => window.clearTimeout(timer);
  }, [cancelView, isZh, pendingRequest]);

  // Resolve links without changing the displayed dataset. Recheck the binding after
  // metadata I/O, since validation caches can disappear or be replaced while loading.
  useEffect(() => {
    if (!viewActive || !discreteViewRequest) {
      lastLink.current = null;
      return;
    }
    if (lastLink.current === discreteViewRequest ||
        (discreteViewRequest.nonce !== undefined && lastLink.current?.nonce === discreteViewRequest.nonce &&
          lastLink.current.identity === discreteViewRequest.identity && lastLink.current.layer === discreteViewRequest.layer)) return;
    lastLink.current = discreteViewRequest;
    manualCadView();
    cancelView();
    activeLink.current = discreteViewRequest;
    // A link supersedes earlier commands, including ones first seen on recheck or focus.
    latestViewTime.current = Math.max(latestViewTime.current, Date.now());
    const current = () => mountedRef.current && activeLink.current === discreteViewRequest;
    const { identity, layer } = discreteViewRequest;
    onDiscreteViewHandled?.();
    type LinkRead = Extract<ViewerRequest, { action: 'workspace_state' | 'get_discretization_preview' }>;
    const read = async (value: LinkRead): ReturnType<typeof request> => {
      for (let retries = 0; current(); retries++) {
        try {
          return await request(value);
        } catch (cause) {
          if (!(cause instanceof WorkspaceBusyError) || retries >= 3 || !current()) throw cause;
          await new Promise<void>((resolve) => {
            const wake = () => {
              window.clearTimeout(timer);
              wakeLinkRetry.current = null;
              resolve();
            };
            const timer = window.setTimeout(wake, busyReadDelay(retries + 1));
            wakeLinkRetry.current = wake;
          });
        }
      }
      throw new CadRequestCancelledError();
    };
    const lookup = async (rechecking = false) => {
      const state = await read({ action: 'workspace_state' });
      if (!current() || !('documents' in state)) return;
      const incoming = state.view_request;
      // Legacy requests have no ordering information until the first snapshot.
      if (!rechecking && incoming && typeof incoming.created_at_ms !== 'number') {
        retiredViewNonces.current.add(incoming.nonce);
      } else {
        acceptViewRequest(incoming);
        if (!current()) {
          setDatasets(state.datasets ?? []);
          return;
        }
      }
      const doc = active.current?.document;
      const available = (state.datasets ?? []).filter((ds) =>
        ds.document_id === SOLVER_INPUT_DOCUMENT_ID ||
        (ds.document_id === doc?.id && ds.revision === doc.revision)
      );
      const match = resolvePreview(available, { identity });
      return match ? { match, datasets: state.datasets ?? [] } : undefined;
    };
    const open = async () => {
      const initial = await lookup();
      if (!initial || !current()) return false;
      const { match } = initial;
      const result = await read({
        action: 'get_discretization_preview',
        document_id: match.document_id,
        expected_revision: match.revision,
        manifest_path: match.manifest_path,
        validation_id: match.validation_id,
        metadata_only: true,
      });
      if (!current() || !('preview' in result) || !result.preview) return false;
      const latest = await lookup(true);
      if (!current() || !latest || previewKey(latest.match) !== previewKey(match)) return false;
      selectionGenerationRef.current++;
      setReplayingStages(false);
      window.electron.precisionCad.cancelDocument?.();
      prepared.current = { key: previewKey(match), preview: result.preview, layer };
      setDatasets(latest.datasets);
      pinnedDataset.current = previewKey(match);
      setSelectedPreviewKey(pinnedDataset.current);
      setLayersReloadNonce((n) => n + 1);
      setError('');
      return true;
    };
    void open().catch(() => false).then((ok) => {
      if (!current()) return;
      activeLink.current = null;
      if (!ok) {
        const msg = previewUnavailable(isZh);
        setError(msg);
        toastError({
          title: isZh ? '离散预览' : 'Discretization preview',
          msg,
        });
      }
    });
  }, [acceptViewRequest, cancelView, discreteViewRequest, isZh, manualCadView, onDiscreteViewHandled, request, viewActive]);

  // Consume one-shot explicit view_request emitted by show_solver_input_preview / show_discretization
  useEffect(() => {
    const vr = pendingRequest;
    if (!vr || vr !== pendingViewRequestRef.current || !viewActive) return;

    const targetManifest = normalizeManifestPath(vr.manifest_path);
    if (vr.manifest_path !== undefined) {
      const matched = resolvePreview(modelDatasets, { manifest_path: vr.manifest_path, validation_id: vr.validation_id });
      if (!matched || (pendingManifestKey.current && pendingManifestKey.current !== previewKey(matched))) {
        const ambiguous = modelDatasets.some((ds) =>
          ds.kind === 'discretization' && normalizeManifestPath(ds.manifest_path) === targetManifest
        );
        if (pendingManifestKey.current || !targetManifest || ambiguous) {
          cancelView();
          setError(previewUnavailable(isZh));
        }
        return;
      }
      pendingManifestKey.current = previewKey(matched);
      const targetKey = previewKey(matched);
      // Keep the displayed preview until a new draft's metadata is readable.
      if (matched !== activeDataset && matched.validation_id?.startsWith('unified-input-')) {
        let cancelled = false;
        const current = () => !cancelled && pendingViewRequestRef.current === vr;
        void request({
          action: 'get_discretization_preview',
          document_id: matched.document_id,
          expected_revision: matched.revision,
          manifest_path: matched.manifest_path,
          validation_id: matched.validation_id,
          metadata_only: true,
        }).then((result) => {
          if (!current()) return;
          if (!('preview' in result) || !result.preview) throw new Error(previewUnavailable(isZh));
          prepared.current = { key: previewKey(matched), preview: result.preview };
          setSelectedPreviewKey(targetKey);
        }).catch((cause: unknown) => {
          if (!current()) return;
          cancelView();
          setError(cause instanceof Error ? cause.message : previewUnavailable(isZh));
        });
        return () => { cancelled = true; };
      }
      setSelectedPreviewKey(targetKey);
      if (matched !== activeDataset) return;
    }

    if (!currentLayers) return;

    setError('');
    pinnedDataset.current = currentLayers.key;
    retiredViewNonces.current.add(vr.nonce);
    pendingViewRequestRef.current = null;
    setPendingRequest(null);
    const preview = currentLayers.preview;
    const hasSolid = previewHasSolid(preview);
    const hasFluid = previewHasFluid(preview);
    if (activeDataset?.kind === 'discretization' && activeDataset.validation_id?.startsWith('unified-input-') && preview.rigids_meta?.length) {
      setShowBody(true);
    }
    const nextDomain = vr.show_domain ?? true;
    const nextGrid = Boolean(vr.show_grid) && hasGridTopology(preview);
    const nextSolid = Boolean(vr.show_solid_particles) && hasSolid;
    const nextFluid = Boolean(vr.show_fluid_particles) && hasFluid;
    userLayerPrefsRef.current = {
      showDomain: nextDomain,
      showGrid: nextGrid,
      showSolidParticles: nextSolid,
      showFluidParticles: nextFluid,
    };
    setLayers({
      ...currentLayers,
      showDomain: nextDomain,
      showGrid: nextGrid,
      showParticles: nextSolid || nextFluid,
      showSolidParticles: nextSolid,
      showFluidParticles: nextFluid,
    });
    setFitSignal((prev) => prev + 1);
    return undefined;
  }, [activeDataset, cancelView, currentLayers, isZh, modelDatasets, pendingRequest, request, viewActive]);

  // Auto-load lightweight metadata-only discretization preview whenever an active dataset exists
  useEffect(() => {
    failedManifest.current = '';
    setLayers(null);
    setLayerBufferGeneration(documentStoreRef.current!.clearLayerBuffers());
    const ready = prepared.current;
    prepared.current = null;
    const key = activePreviewKey;
    const linked = ready?.key === key ? ready : null;
    if (ready && !linked) setError(previewUnavailable(isZh));
    if (!activeManifestPath || !activeDatasetDocId) {
      setMetadataError('');
      return undefined;
    }
    let cancelled = false;
    const metadata = linked ? Promise.resolve({ preview: linked.preview }) : request({
      action: 'get_discretization_preview',
      document_id: activeDatasetDocId,
      expected_revision: activeDatasetRevision,
      manifest_path: activeManifestPath,
      validation_id: validationId,
      metadata_only: true,
    });
    void metadata
      .then((result) => {
        if (cancelled) return;
        if (!('preview' in result) || !result.preview) throw new Error(previewUnavailable(isZh));
        setMetadataError('');
        if (prefsKey.current !== preferenceKey) {
          if (prefsKey.current) savedPrefs.current.set(prefsKey.current, userLayerPrefsRef.current);
          prefsKey.current = preferenceKey;
          userLayerPrefsRef.current = savedPrefs.current.get(preferenceKey) ?? {};
        }
        const preview = result.preview;
        const hasSolid = previewHasSolid(preview);
        const hasFluid = previewHasFluid(preview);
        const requestedLayer = linked?.layer;
        if (linked) {
          setFitSignal((n) => n + 1);
        }

        let showDomain = true;
        let showGrid = false;
        let showSolidParticles = false;
        let showFluidParticles = false;

        if (requestedLayer === 'grid') {
          showGrid = hasGridTopology(preview);
          showSolidParticles = Boolean(userLayerPrefsRef.current.showSolidParticles) && hasSolid;
          showFluidParticles = Boolean(userLayerPrefsRef.current.showFluidParticles) && hasFluid;
          userLayerPrefsRef.current = {
            ...userLayerPrefsRef.current,
            showDomain: true,
            showGrid,
          };
        } else if (requestedLayer === 'particles') {
          showGrid = Boolean(userLayerPrefsRef.current.showGrid) && hasGridTopology(preview);
          showSolidParticles = hasSolid;
          showFluidParticles = hasFluid;
          userLayerPrefsRef.current = {
            ...userLayerPrefsRef.current,
            showDomain: true,
            showSolidParticles,
            showFluidParticles,
          };
        } else {
          const prefs = userLayerPrefsRef.current;
          showDomain = prefs.showDomain ?? true;
          showGrid = Boolean(prefs.showGrid) && hasGridTopology(preview);
          showSolidParticles = (prefs.showSolidParticles ?? false) && hasSolid;
          showFluidParticles = (prefs.showFluidParticles ?? false) && hasFluid;
        }

        setLayers({
          key,
          documentId: activeDatasetDocId,
          revision: activeDatasetRevision,
          preview,
          showDomain,
          showGrid,
          showParticles: showSolidParticles || showFluidParticles,
          showSolidParticles,
          showFluidParticles,
        });
      })
      .catch((cause: unknown) => {
        if (cancelled || isCancelledCadError(cause)) return;
        failedManifest.current = normalizeManifestPath(activeManifestPath);
        setMetadataError(cause instanceof Error ? cause.message : previewUnavailable(isZh));
      });
    return () => {
      cancelled = true;
    };
  }, [activeDatasetDocId, activeDatasetRevision, activeManifestPath, activePreviewKey, isZh, layersReloadNonce, preferenceKey, request, validationId]);

  const activeLayerKey = currentLayers ? JSON.stringify([currentLayers.key, layersReloadNonce]) : '';
  const isMetadataOnlyPreview = Boolean(currentLayers?.preview.metadata_only);
  const currentShowGrid = Boolean(currentLayers?.showGrid);
  const currentShowSolid = Boolean(currentLayers?.showSolidParticles);
  const currentShowFluid = Boolean(currentLayers?.showFluidParticles);
  const hasRigidsMeta = Boolean((currentLayers?.preview.rigids_meta?.length ?? 0) > 0);
  const preview = currentLayers?.preview;
  const activeLayerBuffers = useMemo(
    () => documentStoreRef.current?.getLayerBuffers(activeLayerKey) ?? null,
    [activeLayerKey, layerBufferGeneration]
  );
  const worldMeshes = activeLayerBuffers?.binaryRigids ?? null;
  const rigidPlan = useMemo(
    () => rigidPreview(documentStoreRef.current?.getCurrentDisplay() ?? null, preview, worldMeshes),
    [displayMeta, preview, worldMeshes]
  );
  const visibleRigids = useMemo(() => rigidPlan.visible(hiddenBodyIds), [rigidPlan, hiddenBodyIds]);

  // On-demand binary grid layer (100% lossless leaf_boxes_m); clear immediately when toggled off.
  useEffect(() => {
    if (!currentShowGrid || !activeLayerKey || !isMetadataOnlyPreview) {
      setLayerBufferGeneration(documentStoreRef.current!.setGridLeafBoxes(activeLayerKey, null));
      return undefined;
    }
    let cancelled = false;
    void request({
      action: 'get_discretization_layer',
      document_id: activeDatasetDocId,
      expected_revision: activeDatasetRevision,
      manifest_path: activeManifestPath,
      validation_id: validationId,
      layer: 'grid',
      binary: true,
    })
      .then((result) => {
        if (cancelled) return;
        if ('discretization_layer' in result && result.discretization_layer.leaf_boxes_m) {
          setLayerBufferGeneration(
            documentStoreRef.current!.setGridLeafBoxes(
              activeLayerKey,
              result.discretization_layer.leaf_boxes_m
            )
          );
        } else {
          throw new Error(previewUnavailable(isZh));
        }
      })
      .catch((cause: unknown) => {
        if (cancelled || isCancelledCadError(cause)) return;
        const msg = cause instanceof Error ? cause.message : String(cause);
        setLayerBufferGeneration(documentStoreRef.current!.setGridLeafBoxes(activeLayerKey, null));
        setError(msg);
        toastError({
          title: isZh ? '网格图层加载失败' : 'Grid layer load failed',
          msg,
        });
        userLayerPrefsRef.current = { ...userLayerPrefsRef.current, showGrid: false };
        setLayers((prev) =>
          prev && prev.key === activePreviewKey ? { ...prev, showGrid: false } : prev
        );
      });
    return () => {
      cancelled = true;
    };
  }, [
    activeDatasetDocId,
    activeDatasetRevision,
    activeLayerKey,
    activePreviewKey,
    activeManifestPath,
    validationId,
    currentShowGrid,
    isMetadataOnlyPreview,
    isZh,
    request,
  ]);

  // On-demand binary solid particles layer (100% Float32Array metres); clear immediately when toggled off.
  useEffect(() => {
    if (!currentShowSolid || !activeLayerKey || !isMetadataOnlyPreview) {
      setLayerBufferGeneration(documentStoreRef.current!.setSolidPositions(activeLayerKey, null));
      return undefined;
    }
    let cancelled = false;
    void request({
      action: 'get_discretization_layer',
      document_id: activeDatasetDocId,
      expected_revision: activeDatasetRevision,
      manifest_path: activeManifestPath,
      validation_id: validationId,
      layer: 'particles',
      phase: 'solid',
      binary: true,
    })
      .then((result) => {
        if (cancelled) return;
        if ('discretization_layer' in result && result.discretization_layer.positions_m) {
          setLayerBufferGeneration(
            documentStoreRef.current!.setSolidPositions(
              activeLayerKey,
              result.discretization_layer.positions_m
            )
          );
        } else {
          throw new Error(previewUnavailable(isZh));
        }
      })
      .catch((cause: unknown) => {
        if (cancelled || isCancelledCadError(cause)) return;
        const msg = cause instanceof Error ? cause.message : String(cause);
        setLayerBufferGeneration(documentStoreRef.current!.setSolidPositions(activeLayerKey, null));
        setError(msg);
        toastError({
          title: isZh ? '固相粒子加载失败' : 'Solid particle layer load failed',
          msg,
        });
        userLayerPrefsRef.current = { ...userLayerPrefsRef.current, showSolidParticles: false };
        setLayers((prev) =>
          prev && prev.key === activePreviewKey
            ? { ...prev, showSolidParticles: false, showParticles: prev.showFluidParticles }
            : prev
        );
      });
    return () => {
      cancelled = true;
    };
  }, [
    activeDatasetDocId,
    activeDatasetRevision,
    activeLayerKey,
    activePreviewKey,
    activeManifestPath,
    validationId,
    currentShowSolid,
    isMetadataOnlyPreview,
    isZh,
    request,
  ]);

  // On-demand binary fluid particles layer (100% Float32Array metres); clear immediately when toggled off.
  useEffect(() => {
    if (!currentShowFluid || !activeLayerKey || !isMetadataOnlyPreview) {
      setLayerBufferGeneration(documentStoreRef.current!.setFluidPositions(activeLayerKey, null));
      return undefined;
    }
    let cancelled = false;
    void request({
      action: 'get_discretization_layer',
      document_id: activeDatasetDocId,
      expected_revision: activeDatasetRevision,
      manifest_path: activeManifestPath,
      validation_id: validationId,
      layer: 'particles',
      phase: 'fluid',
      binary: true,
    })
      .then((result) => {
        if (cancelled) return;
        if ('discretization_layer' in result && result.discretization_layer.positions_m) {
          setLayerBufferGeneration(
            documentStoreRef.current!.setFluidPositions(
              activeLayerKey,
              result.discretization_layer.positions_m
            )
          );
        } else {
          throw new Error(previewUnavailable(isZh));
        }
      })
      .catch((cause: unknown) => {
        if (cancelled || isCancelledCadError(cause)) return;
        const msg = cause instanceof Error ? cause.message : String(cause);
        setLayerBufferGeneration(documentStoreRef.current!.setFluidPositions(activeLayerKey, null));
        setError(msg);
        toastError({
          title: isZh ? '液相粒子加载失败' : 'Fluid particle layer load failed',
          msg,
        });
        userLayerPrefsRef.current = { ...userLayerPrefsRef.current, showFluidParticles: false };
        setLayers((prev) =>
          prev && prev.key === activePreviewKey
            ? { ...prev, showFluidParticles: false, showParticles: prev.showSolidParticles }
            : prev
        );
      });
    return () => {
      cancelled = true;
    };
  }, [
    activeDatasetDocId,
    activeDatasetRevision,
    activeLayerKey,
    activePreviewKey,
    activeManifestPath,
    validationId,
    currentShowFluid,
    isMetadataOnlyPreview,
    isZh,
    request,
  ]);

  // On-demand binary rigids layer when preview has rigids_meta and body layer is visible.
  useEffect(() => {
    if (!showBody || !activeLayerKey || !isMetadataOnlyPreview || !hasRigidsMeta) {
      setLayerBufferGeneration(documentStoreRef.current!.setBinaryRigids(activeLayerKey, null));
      return undefined;
    }
    let cancelled = false;
    void request({
      action: 'get_discretization_layer',
      document_id: activeDatasetDocId,
      expected_revision: activeDatasetRevision,
      manifest_path: activeManifestPath,
      validation_id: validationId,
      layer: 'rigids',
      binary: true,
    })
      .then((result) => {
        if (cancelled) return;
        if ('discretization_layer' in result && result.discretization_layer.rigids?.length) {
          setLayerBufferGeneration(
            documentStoreRef.current!.setBinaryRigids(
              activeLayerKey,
              result.discretization_layer.rigids
            )
          );
        } else {
          throw new Error(previewUnavailable(isZh));
        }
      })
      .catch((cause: unknown) => {
        if (cancelled || isCancelledCadError(cause)) return;
        setLayerBufferGeneration(documentStoreRef.current!.setBinaryRigids(activeLayerKey, null));
        setError(cause instanceof Error ? cause.message : String(cause));
      });
    return () => {
      cancelled = true;
    };
  }, [
    activeDatasetDocId,
    activeDatasetRevision,
    activeLayerKey,
    activePreviewKey,
    activeManifestPath,
    validationId,
    hasRigidsMeta,
    isMetadataOnlyPreview,
    request,
    showBody,
  ]);

  const faceLabelMap = useMemo(() => {
    const map = new Map<string, string>();
    const uniqueFaces = displayMeta?.uniqueFaceIds ?? [];
    uniqueFaces.forEach((face, index) => {
      const message =
        displayMeta?.document.model_type === 'rectangular_through_hole_plate' && faceLabels.get(face);
      map.set(
        face,
        message
          ? intl.formatMessage(message)
          : intl.formatMessage(messages.numberedFace, { number: index + 1 })
      );
    });
    return map;
  }, [displayMeta, intl]);

  const resolveFaceLabel = useCallback(
    (faceId: string) => faceLabelMap.get(faceId) ?? faceId,
    [faceLabelMap]
  );

  const { solidCount, fluidCount } = useMemo(() => {
    const pSolid = currentLayers?.preview.phases?.solid?.total_particles;
    const pFluid = currentLayers?.preview.phases?.fluid?.total_particles;
    if (typeof pSolid === 'number' || typeof pFluid === 'number') {
      return { solidCount: pSolid ?? 0, fluidCount: pFluid ?? 0 };
    }
    if (currentLayers?.preview.total_particles) {
      const features =
        model?.model_type === 'feature_model' || model?.model_type === 'surface_mesh'
          ? (model.parameters.features ?? [])
          : [];
      const hasFluidFeature = features.some((item) => resolveFeaturePhase(item) === 'fluid');
      const hasSolidFeature = features.some((item) => resolveFeaturePhase(item) === 'solid');
      if (hasFluidFeature && !hasSolidFeature) {
        return { solidCount: 0, fluidCount: currentLayers.preview.total_particles };
      }
      return { solidCount: currentLayers.preview.total_particles, fluidCount: 0 };
    }
    if (activeDataset?.kind === 'discretization') {
      if (
        typeof activeDataset.solid_particle_count === 'number' ||
        typeof activeDataset.fluid_particle_count === 'number'
      ) {
        return {
          solidCount: activeDataset.solid_particle_count ?? 0,
          fluidCount: activeDataset.fluid_particle_count ?? 0,
        };
      }
      return { solidCount: activeDataset.particle_count ?? 0, fluidCount: 0 };
    }
    return { solidCount: 0, fluidCount: 0 };
  }, [activeDataset, currentLayers, model]);

  const toggleDomain = useCallback(() => {
    if (!currentLayers) return;
    pinnedDataset.current = currentLayers.key;
    cancelView();
    const nextDomain = !currentLayers.showDomain;
    userLayerPrefsRef.current = { ...userLayerPrefsRef.current, showDomain: nextDomain };
    setLayers({ ...currentLayers, showDomain: nextDomain });
  }, [cancelView, currentLayers]);

  const toggleGrid = useCallback(() => {
    if (!currentLayers || !hasGridTopology(currentLayers.preview)) return;
    pinnedDataset.current = currentLayers.key;
    cancelView();
    const nextGrid = !currentLayers.showGrid;
    userLayerPrefsRef.current = { ...userLayerPrefsRef.current, showGrid: nextGrid };
    setLayers({ ...currentLayers, showGrid: nextGrid });
  }, [cancelView, currentLayers]);

  const toggleSolidParticles = useCallback(() => {
    if (!currentLayers || !previewHasSolid(currentLayers.preview)) return;
    pinnedDataset.current = currentLayers.key;
    cancelView();
    const nextSolid = !currentLayers.showSolidParticles;
    userLayerPrefsRef.current = {
      ...userLayerPrefsRef.current,
      showSolidParticles: nextSolid,
      showFluidParticles: currentLayers.showFluidParticles,
    };
    setLayers({
      ...currentLayers,
      showSolidParticles: nextSolid,
      showParticles: nextSolid || currentLayers.showFluidParticles,
    });
  }, [cancelView, currentLayers]);

  const toggleFluidParticles = useCallback(() => {
    if (!currentLayers || !previewHasFluid(currentLayers.preview)) return;
    pinnedDataset.current = currentLayers.key;
    cancelView();
    const nextFluid = !currentLayers.showFluidParticles;
    userLayerPrefsRef.current = {
      ...userLayerPrefsRef.current,
      showSolidParticles: currentLayers.showSolidParticles,
      showFluidParticles: nextFluid,
    };
    setLayers({
      ...currentLayers,
      showFluidParticles: nextFluid,
      showParticles: currentLayers.showSolidParticles || nextFluid,
    });
  }, [cancelView, currentLayers]);

  const isolatePhase = useCallback(
    (phase: 'solid' | 'fluid') => {
      if (!currentLayers) return;
      if (!(phase === 'solid' ? previewHasSolid : previewHasFluid)(currentLayers.preview)) return;
      pinnedDataset.current = currentLayers.key;
      cancelView();
      setShowBody(true);
      setWireframe(true);
      const nextSolid = phase === 'solid';
      const nextFluid = phase === 'fluid';
      userLayerPrefsRef.current = {
        ...userLayerPrefsRef.current,
        showSolidParticles: nextSolid,
        showFluidParticles: nextFluid,
      };
      setLayers({
        ...currentLayers,
        showSolidParticles: nextSolid,
        showFluidParticles: nextFluid,
        showParticles: true,
      });
    },
    [cancelView, currentLayers]
  );

  const showAllLayers = useCallback(() => {
    setShowBody(true);
    setWireframe(false);
    setHiddenBodyIds(new Set());
    setHiddenFaceIds(new Set());
    if (!currentLayers) return;
    pinnedDataset.current = currentLayers.key;
    cancelView();
    const hasSolid = previewHasSolid(currentLayers.preview);
    const hasFluid = previewHasFluid(currentLayers.preview);
    userLayerPrefsRef.current = {
      showDomain: true,
      showGrid: hasGridTopology(currentLayers.preview),
      showSolidParticles: hasSolid,
      showFluidParticles: hasFluid,
    };
    setLayers({
      ...currentLayers,
      showDomain: true,
      showGrid: hasGridTopology(currentLayers.preview),
      showSolidParticles: hasSolid,
      showFluidParticles: hasFluid,
      showParticles: hasSolid || hasFluid,
    });
  }, [cancelView, currentLayers]);

  const particlesOnly = useCallback(() => {
    setWireframe(false);
    if (!currentLayers) return;
    pinnedDataset.current = currentLayers.key;
    cancelView();
    const hasSolid = previewHasSolid(currentLayers.preview);
    const hasFluid = previewHasFluid(currentLayers.preview);
    const hasAnyParticles = hasSolid || hasFluid;
    setShowBody(!hasAnyParticles);
    userLayerPrefsRef.current = {
      ...userLayerPrefsRef.current,
      showGrid: false,
      showSolidParticles: hasSolid,
      showFluidParticles: hasFluid,
    };
    setLayers({
      ...currentLayers,
      showGrid: false,
      showSolidParticles: hasSolid,
      showFluidParticles: hasFluid,
      showParticles: hasAnyParticles,
    });
  }, [cancelView, currentLayers]);

  const handleToggleEntityVisibility = useCallback((bodyKeys: string[]) => {
    if (bodyKeys.length === 0) {
      setShowBody((prev) => !prev);
      return;
    }
    setShowBody(true);
    setHiddenBodyIds((prev) => {
      const allHidden = bodyKeys.every((key) => prev.has(key));
      const next = new Set(prev);
      if (allHidden) {
        for (const key of bodyKeys) next.delete(key);
      } else {
        for (const key of bodyKeys) next.add(key);
      }
      return next;
    });
  }, []);

  const handleSetEntityHidden = useCallback((bodyKeys: string[], hidden: boolean) => {
    if (bodyKeys.length === 0) {
      setShowBody(!hidden);
      return;
    }
    if (!hidden) setShowBody(true);
    setHiddenBodyIds((prev) => {
      const next = new Set(prev);
      if (hidden) {
        for (const key of bodyKeys) next.add(key);
      } else {
        for (const key of bodyKeys) next.delete(key);
      }
      return next;
    });
  }, []);

  const handleRestoreAllHidden = useCallback(() => {
    setShowBody(true);
    setHiddenBodyIds(new Set());
    setHiddenFaceIds(new Set());
  }, []);

  const handleHighlightEntity = useCallback((entityId: string | null, bodyKeys: string[]) => {
    setHighlightedEntityId(entityId);
    setHighlightedBodyKeys(new Set(bodyKeys));
  }, []);

  const handleInspectEntity = useCallback((bodyKeys: string[]) => {
    const primary = bodyKeys[0];
    if (!primary) return;
    setInspectBodyRequest({ bodyKey: primary, nonce: Date.now() });
  }, []);

  const handleCiteTreeEntity = useCallback(
    (entity: { id: string; label: string }) => {
      const currentDoc = active.current?.document;
      if (!currentDoc) return;
      const reference: NativeCADReference = {
        id: `cad-entity:${currentDoc.id}:r${currentDoc.revision}:${entity.id}`,
        provider: 'precision_cad',
        kind: 'cad',
        label: entity.label,
        revision: currentDoc.revision,
        created_at: Date.now(),
        document: currentDoc.id,
        object: entity.id,
        subelements: [],
        source_path: `precision-cad://${currentDoc.id}/r${currentDoc.revision}`,
      };
      window.dispatchEvent(
        new CustomEvent('particraft:native-geometry-reference', {
          detail: {
            directory,
            sessionId,
            references: [reference],
          },
        })
      );
    },
    [directory, sessionId]
  );

  const handleCiteEntity = useCallback(
    (entity: CadEntityInspection) => {
      const currentDoc = active.current?.document;
      if (!currentDoc) return;
      const label =
        entity.bodyLabel && entity.bodyLabel !== entity.faceLabel
          ? `${entity.bodyLabel} · ${entity.faceLabel}`
          : entity.faceLabel;
      const reference: NativeCADReference = {
        id: `cad-face:${currentDoc.id}:r${currentDoc.revision}:${entity.faceId}`,
        provider: 'precision_cad',
        kind: 'cad',
        label,
        revision: currentDoc.revision,
        created_at: Date.now(),
        document: currentDoc.id,
        object: entity.bodyId || currentDoc.id,
        subelements: [entity.faceId],
        source_path: `precision-cad://${currentDoc.id}/r${currentDoc.revision}`,
      };
      window.dispatchEvent(
        new CustomEvent('particraft:native-geometry-reference', {
          detail: {
            directory,
            sessionId,
            references: [reference],
          },
        })
      );
    },
    [directory, sessionId]
  );

  const layerControls = useMemo<PrecisionCadLayerControls | undefined>(() => {
    if (!model && !currentLayers && activeDataset?.kind !== 'discretization') return undefined;
    return {
      showBody,
      wireframe,
      showDomain: currentLayers?.showDomain ?? false,
      showGrid: currentLayers?.showGrid ?? false,
      showSolidParticles: currentLayers?.showSolidParticles ?? false,
      showFluidParticles: currentLayers?.showFluidParticles ?? false,
      solidCount,
      fluidCount,
      hasDiscretization: Boolean(currentLayers || activeDataset?.kind === 'discretization'),
      gridKind:
        currentLayers?.preview.grid_kind ??
        (activeDataset?.kind === 'discretization' ? activeDataset.grid_kind : undefined),
      onToggleBody: () => setShowBody((prev) => !prev),
      onToggleWireframe: () => {
        manualCadView();
        setWireframe((prev) => !prev);
      },
      onToggleDomain: toggleDomain,
      onToggleGrid: toggleGrid,
      onToggleSolidParticles: toggleSolidParticles,
      onToggleFluidParticles: toggleFluidParticles,
      onShowAllLayers: showAllLayers,
      onParticlesOnly: particlesOnly,
    };
  }, [
    activeDataset,
    currentLayers,
    fluidCount,
    manualCadView,
    model,
    particlesOnly,
    showAllLayers,
    showBody,
    solidCount,
    toggleDomain,
    toggleFluidParticles,
    toggleGrid,
    toggleSolidParticles,
    wireframe,
  ]);

  return (
    <section className="flex h-full min-h-0 flex-col gap-2 py-2" aria-busy={working}>
      <PrecisionCadViewport
        className="min-h-40 flex-1"
        viewKey={model?.id ? `particraft.cad-view.v2.${sessionId}.${model.id}` : undefined}
        documentStore={documentStoreRef.current}
        meshGeneration={displayMeta?.generation ?? 0}
        document={model ?? null}
        documentId={model?.id ?? null}
        revision={model?.revision ?? null}
        documentVolumeMm3={displayMeta?.measurements.volume_mm3}
        selectedFaceId={selection?.face_id ?? null}
        onRendered={onRendered}
        draftPreview={activeDatasetDocId === SOLVER_INPUT_DOCUMENT_ID && validationId?.startsWith('unified-input-')}
        discretization={currentLayers?.preview}
        gridLeafBoxesM={activeLayerBuffers?.gridLeafBoxesM ?? null}
        solidPositionsM={activeLayerBuffers?.solidPositionsM ?? null}
        fluidPositionsM={activeLayerBuffers?.fluidPositionsM ?? null}
        binaryRigids={visibleRigids}
        replacedBodyIds={rigidPlan.replaced}
        showBody={showBody}
        wireframe={wireframe}
        sectionRequest={sectionRequest}
        onManualSectionChange={manualCadView}
        showDomain={currentLayers?.showDomain}
        showGrid={currentLayers?.showGrid}
        showParticles={currentLayers?.showParticles}
        showSolidParticles={currentLayers?.showSolidParticles}
        showFluidParticles={currentLayers?.showFluidParticles}
        hiddenBodyIds={hiddenBodyIds}
        hiddenFaceIds={hiddenFaceIds}
        highlightedBodyKeys={highlightedBodyKeys}
        inspectBodyRequest={inspectBodyRequest}
        onHiddenBodyIdsChange={setHiddenBodyIds}
        onHiddenFaceIdsChange={setHiddenFaceIds}
        fitSignal={fitSignal}
        resolveFaceLabel={resolveFaceLabel}
        onCiteEntity={handleCiteEntity}
        layerControls={layerControls}
        topLeftOverlay={
          model ? (
            <PrecisionCadModelTree
              documents={documents}
              document={model}
              rigidFeatureBodies={rigidPlan.features}
              uniqueBodyKeys={displayMeta?.uniqueBodyKeys}
              volumeMm3={displayMeta?.measurements.volume_mm3}
              working={working}
              datasets={treeDatasets}
              selectedDatasetPath={activeDatasetPath}
              layers={currentLayers}
              showBody={showBody}
              hiddenBodyIds={hiddenBodyIds}
              hiddenFaceIds={hiddenFaceIds}
              highlightedEntityId={highlightedEntityId}
              onSelectDocument={(id) => {
                manualCadView();
                pinnedRevision.current = undefined;
                cancelView();
                pinnedDocument.current = id;
                const generation = ++selectionGenerationRef.current;
                setReplayingStages(false);
                window.electron.precisionCad.cancelDocument?.();
                void run(async () => {
                  if (generation !== selectionGenerationRef.current) return;
                  const target = documents.find((document) => document.id === id);
                  if (!target) return;
                  const result = await request({ action: 'get_document', document_id: id, revision: target.revision });
                  if (generation !== selectionGenerationRef.current) return;
                  if ('document' in result) publish(result);
                  await refresh();
                }, false, true);
              }}
              onToggleBody={() => setShowBody((prev) => !prev)}
              onToggleEntityVisibility={handleToggleEntityVisibility}
              onSetEntityHidden={handleSetEntityHidden}
              onRestoreAllHidden={handleRestoreAllHidden}
              onHighlightEntity={handleHighlightEntity}
              onInspectEntity={handleInspectEntity}
              onCiteEntity={handleCiteTreeEntity}
              onToggleGrid={toggleGrid}
              onToggleSolidParticles={toggleSolidParticles}
              onToggleFluidParticles={toggleFluidParticles}
              onIsolatePhase={isolatePhase}
              onShowAllLayers={showAllLayers}
              onParticlesOnly={particlesOnly}
            />
          ) : undefined
        }
        loadingMessage={
          isLiveRunning
            ? isZh
              ? '正在生成三维几何模型，实时同步渲染中…'
              : 'Generating 3D geometry, rendering live…'
            : undefined
        }
        onFaceSelected={(picked) => {
          setHighlightedEntityId(null);
          setHighlightedBodyKeys(new Set());
          const document = active.current?.document;
          if (
            picked &&
            (picked.documentId !== document?.id || picked.revision !== document.revision)
          )
            return;
          selectFace(picked?.faceId ?? null);
        }}
      />
      {!error && pendingRequest && (
        <p role="status" className="text-xs">{isZh ? '已请求预览，正在加载' : 'Preview requested, loading'}</p>
      )}
      {(error || metadataError || refreshError) && (
        <p role="alert" className="text-text-danger">
          {error || metadataError || refreshError}
        </p>
      )}
    </section>
  );
}
