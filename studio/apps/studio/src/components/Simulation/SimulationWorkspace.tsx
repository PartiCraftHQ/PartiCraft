import { ResultFieldSelect } from './ResultFieldSelect';
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
} from 'react';
import { useNavigate, useSearchParams } from 'react-router';
import { motion } from 'framer-motion';
import { defineMessages, useIntl } from '../../i18n';
import { AlertCircle, BarChart3, PanelLeft } from 'lucide-react';
import { AppSelect } from '../ui/AppSelect';
import { HintTooltip } from '../ui/Tooltip';
import { CadPartIcon } from '../DeliverableFileIcon';
import { acpGetSessionListItem } from '../../acp/sessions';
import { AppEvents } from '../../constants/events';
import { useProject } from '../../projects/ProjectContext';
import { resolveNativeFields, type NativeFields } from '../../geometry/nativeFields';
import { useWorkflow } from '../../workflow/useWorkflow';
import { ParticlePreview } from './ParticlePreview';
import { lifecycleText, newerJob, progressLabel, jobDiagnostics } from '../../jobs/lifecycle';
import { IndependentResultPreview, type ImportedResultSeries } from './IndependentResultPreview';
import {
  hasNativeGeometry,
  NativeGeometryPanel,
  useNativeGeometryState,
} from '../Geometry/NativeGeometryPanel';
import { previewUnavailable, resolvePreview } from '../Geometry/discretePreview';
import { toastError } from '../../toasts';
import type { CadViewTarget } from '../../geometry/precisionCad';
import { markCadInteraction, takeCadViewRequest } from '../Geometry/cadViewRequests';
import { PrecisionCadPanel } from '../Geometry/PrecisionCadPanel';
import type { PointCloud } from './pointCloud';
import {
  currentNativeWorkspace,
  isIntegrationSolverWorkspace,
  resultIsOutdated,
  usesNativeWorkspace,
} from '../../geometry/nativeWorkspace';
import type { NativeGeometryState, NativeWorkspaceMode } from '../../geometry/types';
import { FieldLegend } from './FieldLegend';
import { themeDefaultDisplay, type ParticleAppearance } from './viewSettings';
import { renderingMessages } from './RenderingControls';
import { viewportPalette } from './viewportTheme';
import {
  ResultPlayback,
  type VideoExportFormat,
  type VideoExportResolution,
} from './ResultPlayback';
import { hasResultField, restoredResultRevision, resultCatalog, rigidPreview } from './resultField';
import { Button } from '../ui/button';
import {
  CudaRequiredDialog,
  isLocalCudaMissingError,
  isLocalCudaMissingReport,
} from '../settings/compute/CudaRequiredDialog';
import { hasRunningEllipsis } from '../../utils';
import { GpuPressureNotice, ProjectResources } from '../Geometry/ProjectResources';
import * as NavigationContextModule from '../Layout/NavigationContext';
import { NAV_DIMENSIONS } from '../Layout/constants';
import type { SurfaceMode } from './SimulationScene';
import { frameRequestKey, isRenderedFrameCurrent } from './viewerReadiness';
import { FIELD_COLORS, fieldRange, formatScaleNumber } from './viewerColors';
import { renderCanvasNow } from './renderCapabilities';
import { ScheduledVideoEncoder } from './scheduledVideoEncoder';
import { encodeGif } from './gifEncoder';
import { buildCanonicalGifSchedule } from './resultTiming';
import {
  equilibriumTimeQuantity,
  equilibriumTotalTimeQuantity,
  formatRmsSpeed,
  isEquilibrating,
  progressPercent,
  quantity,
} from '../../jobs/progress';
import { sanitizeClientErrorText } from '../../acp/errors';
import {
  RESULT_CACHE_PRIORITY,
  buildResultFrameKey,
  measureOctreeGridBytes,
  measureParticleFrameBytes,
  sharedResultMemoryBudget,
} from './resultMemoryBudget';
import { scheduleFrameFieldValidityPrecompute } from './particleMaskWorker';
import {
  clearPointCloudCache,
  loadJobOctreeGrid,
  simulationRequest,
  SolverRequestError,
  loadPointCloud,
  solverRequest,
  type ComputationalGrid,
  type ParticleFrame,
  type ResultManifest,
  type SimulationCase,
  type SimulationGeometry,
  type SimulationJob,
  type ComputationalDomain,
  type ResultField,
} from './simulationClient';

type WorkspaceTab = 'model' | 'result';

const MIN_WORKSPACE_WIDTH = 380;
const MIN_CHAT_PANE_WIDTH = 320;
const HALF_SCREEN_MIN_AVAILABLE_WIDTH = 480;
const HALF_SCREEN_MIN_CHAT_WIDTH = 220;
const MODELING_AUTO_WORKSPACE_RATIO = 0.56;
const FALLBACK_MAX_WORKSPACE_WIDTH = 2400;
const COLLAPSED_WORKSPACE_WIDTH = 0;
const WORKSPACE_WIDTH_STORAGE_KEY = 'mpm-studio.workspace-width.v2';

function resolveOptionalNavigationHook(): () => NavigationContextModule.NavigationContextValue | null {
  try {
    const safeHook = NavigationContextModule.useNavigationContextSafe;
    if (typeof safeHook === 'function') return safeHook;
  } catch {
    // Partial test mocks may only define useNavigationContext.
  }
  try {
    const hook = NavigationContextModule.useNavigationContext;
    if (typeof hook === 'function') {
      return () => {
        try {
          return hook();
        } catch {
          return null;
        }
      };
    }
  } catch {
    // NavigationContext may be unavailable in isolated test harnesses.
  }
  return () => null;
}

const useOptionalNavigationContext = resolveOptionalNavigationHook();

interface WorkspaceState {
  geometryId?: string;
  jobId?: string;
  open?: boolean;
  tab?: WorkspaceTab;
  selectedField?: string;
  selectedPhase?: string;
  selectedFrame?: number;
  showParticles?: boolean;
  surfaceMode?: SurfaceMode;
  resultCommandRevision?: number;
}

const i18n = defineMessages({
  precisionCad: { id: 'precisionCad.workspace', defaultMessage: 'Precision CAD' },
  precisionCadUnavailable: {
    id: 'precisionCad.runtimeUnavailable',
    defaultMessage: 'The modeling runtime is unavailable. Reopen the application after the installation is repaired.',
  },
  model: { id: 'mpm.viewer.model', defaultMessage: 'Model' },
  pre: { id: 'mpm.workspace.pre', defaultMessage: 'Pre-processing' },
  post: { id: 'mpm.workspace.post', defaultMessage: 'Post-processing' },
  switching: { id: 'mpm.workspace.switching', defaultMessage: 'Preparing view…' },
  switchFailed: {
    id: 'mpm.workspace.switchFailed',
    defaultMessage: 'The view could not be changed. Review the diagnosis in chat.',
  },
  outdated: {
    id: 'mpm.workspace.outdated',
    defaultMessage: 'Results are from the model before modification.',
  },
  legacy: {
    id: 'mpm.workspace.legacy',
    defaultMessage: 'This result uses a separate compatible viewer.',
  },
  result: { id: 'mpm.viewer.result', defaultMessage: 'Results' },
  emptyModel: {
    id: 'mpm.viewer.emptyModel',
    defaultMessage: 'Create or import a geometry to view it here.',
  },
  emptyResult: {
    id: 'mpm.viewer.emptyResult',
    defaultMessage: 'Simulation results will appear here.',
  },
  unboundHistory: {
    id: 'mpm.viewer.unboundHistory',
    defaultMessage:
      'This older conversation has no separate model folder. Import its geometry into a project conversation to view it.',
  },
  restoreFailed: {
    id: 'mpm.viewer.restoreFailed',
    defaultMessage:
      'The model could not be loaded. Check that the project folder is available, then retry.',
  },
  retry: { id: 'mpm.viewer.retry', defaultMessage: 'Retry' },
  interact: {
    id: 'mpm.viewer.interact',
    defaultMessage:
      'Left drag to rotate, right or Shift drag to pan, scroll to zoom, double-click to fit',
  },
  fit: { id: 'mpm.viewer.fit', defaultMessage: 'Fit to view' },
  preview: { id: 'mpm.viewer.preview', defaultMessage: '3D model preview' },
  particles: { id: 'mpm.viewer.particles', defaultMessage: 'Show particles' },
  transparent: { id: 'mpm.viewer.transparent', defaultMessage: 'Translucent' },
  wireframe: { id: 'mpm.viewer.wireframe', defaultMessage: 'Wireframe' },
  solidMode: { id: 'mpm.viewer.solidMode', defaultMessage: 'Solid' },
  displayMode: { id: 'mpm.viewer.displayMode', defaultMessage: 'Surface display' },
  field: { id: 'mpm.viewer.field', defaultMessage: 'Result field' },
  direction: { id: 'mpm.viewer.direction', defaultMessage: 'Component' },
  directionNone: { id: 'mpm.viewer.directionNone', defaultMessage: 'Scalar field' },
  magnitude: { id: 'mpm.viewer.magnitude', defaultMessage: 'Magnitude' },
  axisX: { id: 'mpm.viewer.axisX', defaultMessage: 'X' },
  axisY: { id: 'mpm.viewer.axisY', defaultMessage: 'Y' },
  axisZ: { id: 'mpm.viewer.axisZ', defaultMessage: 'Z' },
  frame: { id: 'mpm.viewer.frame', defaultMessage: '{current}/{total}' },
  timeFrame: { id: 'mpm.viewer.timeFrame', defaultMessage: 'Result time frame' },
  workspace: { id: 'mpm.viewer.workspace', defaultMessage: 'Simulation workspace' },
  resize: { id: 'mpm.viewer.resize', defaultMessage: 'Resize simulation workspace' },
  collapse: { id: 'mpm.viewer.collapse', defaultMessage: 'Collapse simulation workspace' },
  expand: { id: 'mpm.viewer.expand', defaultMessage: 'Open simulation workspace' },
  tabs: { id: 'mpm.viewer.tabs', defaultMessage: 'Simulation tabs' },
  pressure: { id: 'mpm.viewer.pressure', defaultMessage: 'Pressure' },
  phase: { id: 'mpm.viewer.phase', defaultMessage: 'Material' },
  all: { id: 'mpm.viewer.all', defaultMessage: 'All materials' },
  water: { id: 'mpm.viewer.water', defaultMessage: 'Water' },
  solid: { id: 'mpm.viewer.solid', defaultMessage: 'Solid' },
  particleMaterial: { id: 'mpm.viewer.particleMaterial', defaultMessage: 'Particles' },
  velocity_magnitude: { id: 'mpm.viewer.velocity_magnitude', defaultMessage: 'Velocity' },
  velocity_x: { id: 'mpm.viewer.velocity_x', defaultMessage: 'Velocity X' },
  velocity_y: { id: 'mpm.viewer.velocity_y', defaultMessage: 'Velocity Y' },
  velocity_z: { id: 'mpm.viewer.velocity_z', defaultMessage: 'Velocity Z' },
  displacement_magnitude: {
    id: 'mpm.viewer.displacement_magnitude',
    defaultMessage: 'Displacement',
  },
  displacement_x: { id: 'mpm.viewer.displacement_x', defaultMessage: 'Displacement X' },
  displacement_y: { id: 'mpm.viewer.displacement_y', defaultMessage: 'Displacement Y' },
  displacement_z: { id: 'mpm.viewer.displacement_z', defaultMessage: 'Displacement Z' },
});

const tabs: Array<{ value: WorkspaceTab; label: typeof i18n.model }> = [
  { value: 'model', label: i18n.model },
  { value: 'result', label: i18n.result },
];

type FieldGroup = {
  id: string;
  primary: ResultField;
  components: Partial<Record<'magnitude' | 'x' | 'y' | 'z', ResultField>>;
  vector: boolean;
};

const parseVectorFieldKey = (
  key: string
): { group: 'velocity' | 'displacement'; component: 'magnitude' | 'x' | 'y' | 'z' } | null => {
  const legacy = /^(velocity|displacement)_(magnitude|x|y|z)$/.exec(key);
  if (legacy) {
    return {
      group: legacy[1] as 'velocity' | 'displacement',
      component: legacy[2] as 'magnitude' | 'x' | 'y' | 'z',
    };
  }
  const pub = /^(velocity|displacement)__(magnitude|component_([012]))$/.exec(key);
  if (pub) {
    const compMap = { '0': 'x', '1': 'y', '2': 'z' } as const;
    return {
      group: pub[1] as 'velocity' | 'displacement',
      component: pub[2] === 'magnitude' ? 'magnitude' : compMap[pub[3] as '0' | '1' | '2'],
    };
  }
  return null;
};

const pickDefaultResultField = (fields: ResultField[] | undefined): string => {
  const keys = (fields ?? []).map((f) => f.key);
  for (const preferred of [
    'velocity__magnitude',
    'velocity_magnitude',
    'displacement__magnitude',
    'displacement_magnitude',
    'pressure',
  ]) {
    if (keys.includes(preferred)) return preferred;
  }
  return keys[0] ?? '';
};

const buildFieldGroups = (fields: ResultField[] | undefined): FieldGroup[] => {
  const groups = new Map<string, FieldGroup>();
  for (const field of fields ?? []) {
    const parsed = parseVectorFieldKey(field.key);
    const id = parsed?.group ?? field.key;
    const current = groups.get(id);
    if (!current) {
      groups.set(id, {
        id,
        primary: field,
        components: parsed ? { [parsed.component]: field } : {},
        vector: Boolean(parsed),
      });
      continue;
    }
    if (parsed) {
      current.vector = true;
      current.components[parsed.component] = field;
      if (parsed.component === 'magnitude') current.primary = field;
    }
  }
  return [...groups.values()];
};

const clampWidth = (width: number, maxWidth = FALLBACK_MAX_WORKSPACE_WIDTH): number =>
  Math.min(Math.max(MIN_WORKSPACE_WIDTH, maxWidth), Math.max(MIN_WORKSPACE_WIDTH, width));

const readStoredWidth = (): number => {
  try {
    const stored = Number.parseInt(localStorage.getItem(WORKSPACE_WIDTH_STORAGE_KEY) ?? '', 10);
    return Number.isFinite(stored) ? clampWidth(stored) : 600;
  } catch {
    return 600;
  }
};

const saveWorkspacePreference = (key: string, value: string): void => {
  try {
    localStorage.setItem(key, value);
  } catch {
    // A full or unavailable preference store must not interrupt viewing or drag cleanup.
  }
};

const readWorkspaceState = (key: string): WorkspaceState | null => {
  try {
    const raw = localStorage.getItem(key);
    if (!raw) return null;
    const value = JSON.parse(raw) as WorkspaceState;
    if (!value || typeof value !== 'object') return null;
    return value;
  } catch {
    return null;
  }
};

function EmptyTab({ tab }: { tab: WorkspaceTab }) {
  const intl = useIntl();
  const Icon = tab === 'model' ? CadPartIcon : BarChart3;
  return (
    <div className="flex min-h-[260px] flex-col items-center justify-center gap-3 px-6 text-center">
      <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-border-primary bg-background-secondary/70 text-text-tertiary">
        <Icon className="h-4 w-4" strokeWidth={1.6} aria-hidden="true" />
      </div>
      <p className="max-w-[240px] text-xs leading-relaxed text-text-secondary">
        {intl.formatMessage(tab === 'model' ? i18n.emptyModel : i18n.emptyResult)}
      </p>
    </div>
  );
}

type SessionModelingSignal = {
  active: boolean;
  hint: string;
  triggerCount: number;
};

const DIRECT_MODELING_TOOLS = new Set([
  'create_precision_cad_plate',
  'create_precision_cad_model',
  'append_precision_cad_feature',
  'replace_precision_cad_feature',
  'replace_precision_cad_model',
  'move_precision_cad_face',
  'set_precision_cad_parameter',
  'import_precision_cad_geometry',
  'discretize_precision_cad_geometry',
  'mesh_precision_cad_geometry',
  'run_native_geometry',
  'import_native_geometry',
  'create_model',
  'create_heightfield_solid',
  'import_geometry',
  'create_cartesian_grid',
  'fill_geometry_particles',
  'show_discretization',
  'validate_solver_input',
  'import_solver_case',
  'compose_solver_case',
  'show_solver_input_preview',
  'prepare_solver_assets',
  'prepare_precision_cad_solver_assets',
]);

export const PYTHON_MODELING_SOURCE_RE =
  /(?:particraft_cad|\bOCP\b|publish_parts|publish_shape|\bScene\s*\(|gmsh|discretize|\.step\b|\.stp\b|\.brep\b|\.iges\b|\.igs\b|\.stl\b|\.obj\b)/i;

function getBaseToolName(rawName: string): string {
  const trimmed = rawName.trim();
  const idx = trimmed.lastIndexOf('__');
  return idx === -1 ? trimmed : trimmed.slice(idx + 2);
}

function describeModelingTool(
  toolName: string,
  title: string,
  isZh: boolean,
  rawInput?: unknown
): string | null {
  const baseName = getBaseToolName(toolName || title);
  const inputRecord =
    typeof rawInput === 'object' && rawInput !== null && !Array.isArray(rawInput)
      ? (rawInput as Record<string, unknown>)
      : null;

  if (baseName === 'run_project_python') {
    const source = typeof inputRecord?.source === 'string' ? inputRecord.source.trim() : '';
    if (source.length > 0 && !PYTHON_MODELING_SOURCE_RE.test(source)) {
      return null;
    }
    const stageTitle =
      typeof inputRecord?.title === 'string' && inputRecord.title.trim()
        ? inputRecord.title.trim()
        : title && title !== toolName
          ? title.trim()
          : '';
    if (stageTitle) {
      return isZh ? `正在执行建模阶段：${stageTitle}…` : `Running modeling stage: ${stageTitle}…`;
    }
    return isZh ? '正在执行 Python 参数化三维几何脚本…' : 'Running Python 3D CAD script…';
  }

  if (!DIRECT_MODELING_TOOLS.has(baseName)) {
    return null;
  }

  if (baseName === 'import_solver_case') {
    return isZh ? '正在导入并校验既有算例…' : 'Importing and validating solver case…';
  }
  if (baseName === 'compose_solver_case') {
    return isZh ? '正在组装并校验求解算例…' : 'Assembling and validating solver case…';
  }
  if (/discretize|particles|grid|validate_solver_input|show_solver_input_preview|prepare_.*solver_assets/i.test(baseName)) {
    return isZh ? '正在生成并同步粒子与网格离散预览…' : 'Generating & syncing discretization preview…';
  }
  if (/mesh/i.test(baseName)) {
    return isZh ? '正在生成四面体网格…' : 'Generating tetrahedral mesh…';
  }
  if (/import/i.test(baseName)) {
    return isZh ? '正在导入三维几何模型…' : 'Importing 3D geometry…';
  }
  const cleanTitle = title && title !== toolName ? title.trim() : '';
  return cleanTitle || (isZh ? '正在执行精确三维建模操作…' : 'Executing 3D CAD operation…');
}

const MODELING_SETTLE_DELAY_MS = 600;

// Prompt boundaries can arrive while the workspace is unmounted on another route.
const modelingReplies = new Map<string, { collapsedInCurrentReply: boolean }>();
function resetModelingReply(event: Event) {
  const sid = (event as CustomEvent<{ sessionId?: string }>).detail?.sessionId;
  if (sid) modelingReplies.delete(sid);
}
window.addEventListener(AppEvents.SESSION_PROMPT_STARTED, resetModelingReply);
window.addEventListener(AppEvents.SESSION_PROMPT_FINISHED, resetModelingReply);

/** The session-scoped MPM workspace mounted beside PartiCraft's chat view. */
export function SimulationWorkspace({ hidden = false }: { hidden?: boolean }) {
  const intl = useIntl();
  const isZh = (intl.locale ?? '').toLowerCase().startsWith('zh');
  const [searchParams] = useSearchParams();
  const sessionId = searchParams.get('resumeSessionId') ?? '';
  const requestedJob = searchParams.get('resultJob');
  const resultJob = requestedJob && /^(job|run)-[a-f0-9]+$/.test(requestedJob) ? requestedJob : null;
  const [modelingBySession, setModelingBySession] = useState<Record<string, SessionModelingSignal>>(
    {}
  );
  const activeModelingCountRef = useRef<Map<string, number>>(new Map());
  const modelingSettleTimersRef = useRef<Map<string, number>>(new Map());

  useEffect(() => {
    const settleTimers = modelingSettleTimersRef.current;
    return () => {
      for (const timer of settleTimers.values()) {
        window.clearTimeout(timer);
      }
      settleTimers.clear();
    };
  }, []);

  useEffect(() => {
    const clearSettleTimer = (sid: string) => {
      const existingTimer = modelingSettleTimersRef.current.get(sid);
      if (existingTimer !== undefined) {
        window.clearTimeout(existingTimer);
        modelingSettleTimersRef.current.delete(sid);
      }
    };

    const onToolStarted = (event: Event) => {
      const detail = (
        event as CustomEvent<{
          sessionId?: string;
          toolName?: string;
          title?: string;
          rawInput?: unknown;
        }>
      ).detail;
      const sid = detail?.sessionId;
      if (!sid) return;
      const toolHint = describeModelingTool(
        detail.toolName ?? '',
        detail.title ?? '',
        isZh,
        detail.rawInput
      );
      if (!toolHint) return;
      clearSettleTimer(sid);
      activeModelingCountRef.current.set(sid, (activeModelingCountRef.current.get(sid) ?? 0) + 1);
      setModelingBySession((prev) => ({
        ...prev,
        [sid]: {
          active: true,
          hint: toolHint,
          triggerCount: (prev[sid]?.triggerCount ?? 0) + 1,
        },
      }));
    };
    const onToolCompleted = (event: Event) => {
      const sid = (event as CustomEvent<{ sessionId?: string }>).detail?.sessionId;
      if (!sid) return;
      const activeCount = activeModelingCountRef.current.get(sid) ?? 0;
      if (activeCount <= 0) return;
      const nextCount = activeCount - 1;
      if (nextCount > 0) {
        activeModelingCountRef.current.set(sid, nextCount);
        return;
      }
      activeModelingCountRef.current.delete(sid);
      clearSettleTimer(sid);
      setModelingBySession((prev) => {
        const existing = prev[sid];
        if (!existing || !existing.active) return prev;
        return {
          ...prev,
          [sid]: {
            ...existing,
            hint: isZh ? '正在同步三维模型显示…' : 'Syncing 3D viewport…',
          },
        };
      });
      const timer = window.setTimeout(() => {
        modelingSettleTimersRef.current.delete(sid);
        setModelingBySession((prev) => {
          const existing = prev[sid];
          if (!existing || !existing.active) return prev;
          return {
            ...prev,
            [sid]: { ...existing, active: false, hint: '' },
          };
        });
      }, MODELING_SETTLE_DELAY_MS);
      modelingSettleTimersRef.current.set(sid, timer);
    };
    const onPromptFinished = (event: Event) => {
      const sid = (event as CustomEvent<{ sessionId?: string }>).detail?.sessionId;
      if (!sid) return;
      clearSettleTimer(sid);
      activeModelingCountRef.current.delete(sid);
      setModelingBySession((prev) => {
        const existing = prev[sid];
        if (!existing) return prev;
        return {
          ...prev,
          [sid]: { ...existing, active: false, hint: '' },
        };
      });
    };

    window.addEventListener(AppEvents.SESSION_TOOL_STARTED, onToolStarted);
    window.addEventListener(AppEvents.SESSION_TOOL_COMPLETED, onToolCompleted);
    window.addEventListener(AppEvents.SESSION_PROMPT_FINISHED, onPromptFinished);
    return () => {
      window.removeEventListener(AppEvents.SESSION_TOOL_STARTED, onToolStarted);
      window.removeEventListener(AppEvents.SESSION_TOOL_COMPLETED, onToolCompleted);
      window.removeEventListener(AppEvents.SESSION_PROMPT_FINISHED, onPromptFinished);
    };
  }, [isZh]);

  const modelingSignal = sessionId ? modelingBySession[sessionId] : undefined;

  return (
    <SessionWorkspace
      key={sessionId || 'new'}
      sessionId={sessionId}
      hidden={hidden}
      resultJob={resultJob}
      resultBackend={searchParams.get('resultBackend') === 'compute' ? 'compute' : 'mpm'}
      nativeResult={searchParams.get('nativeResult') === '1'}
      modelingSignal={modelingSignal}
    />
  );
}

function SessionWorkspace({
  sessionId,
  hidden,
  resultJob,
  resultBackend,
  nativeResult: requestedNativeResult,
  modelingSignal,
}: {
  sessionId: string;
  hidden: boolean;
  resultJob: string | null;
  resultBackend: 'mpm' | 'compute';
  nativeResult: boolean;
  modelingSignal?: SessionModelingSignal;
}) {
  const intl = useIntl();
  const navigate = useNavigate();
  const navContext = useOptionalNavigationContext();
  const { selectProject } = useProject();
  const [cudaDialogState, setCudaDialogState] = useState<{
    open: boolean;
    reason?: string;
    onReady?: () => void | Promise<void>;
  }>({ open: false });
  const [cadRuntime, setCadRuntime] = useState<{ available: boolean; independent: boolean } | null>(
    () => typeof window.electron?.precisionCad?.independent === 'function'
      ? null
      : { available: false, independent: false }
  );
  const usesLegacyCad = cadRuntime?.independent === false;
  const independentCad = cadRuntime?.independent === true;
  const nativeResult = usesLegacyCad && requestedNativeResult;
  const [imported, setImported] = useState<{
    directory: string;
    series: ImportedResultSeries;
    selection?: number;
    nativeFields?: NativeFields;
  } | null>(null);
  const workspaceStorageKey = `mpm-studio.workspace.v2.${sessionId}`;
  const saved = useRef(sessionId ? readWorkspaceState(workspaceStorageKey) : null).current;
  const [activeCase, setActiveCase] = useState<SimulationCase | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);
  const [job, setJob] = useState<SimulationJob | null>(null);
  // Commands and polls may settle before React commits either update. Gate
  // side effects on the same synchronous observation that advances the view.
  const observedJob = useRef<SimulationJob | null>(null);
  const [jobOffline, setJobOffline] = useState(false);
  const [resultsPending, setResultsPending] = useState(false);
  const [command, setCommand] = useState<'sending' | 'unconfirmed' | null>(null);
  const commandPending = useRef(false);
  const commandGeneration = useRef(0);
  const [manifest, setManifest] = useState<ResultManifest | null>(null);
  const [manifestKey, setManifestKey] = useState('');
  const [frame, setFrame] = useState<ParticleFrame | null>(null);
  // A selected frame and the frame currently displayed by the renderer are
  // different states while a request is in flight. Keep an explicit identity
  // so visual capture can never label an older frame as the newly selected one.
  const [loadedFrameKey, setLoadedFrameKey] = useState('');
  const [renderedModelKey, setRenderedModelKey] = useState('');
  const [renderedResultKey, setRenderedResultKey] = useState('');
  const [open, setOpen] = useState(Boolean(resultJob) || (saved?.open ?? false));
  const openRef = useRef(open);
  openRef.current = open;
  const [tab, setTab] = useState<WorkspaceTab>(
    resultJob && !nativeResult
      ? 'result'
      : modelingSignal?.active
        ? 'model'
        : (saved?.tab ?? 'model')
  );
  const [showParticles, setShowParticles] = useState(saved?.showParticles ?? false);
  const [surfaceMode, setSurfaceMode] = useState<SurfaceMode>(saved?.surfaceMode ?? 'solid');
  const [selectedFrame, setSelectedFrame] = useState(saved?.selectedFrame ?? 0);
  const [selectedField, setSelectedField] = useState(saved?.selectedField ?? 'pressure');
  const [selectedPhase, setSelectedPhase] = useState(saved?.selectedPhase ?? 'all');
  const [resultAppearance, setResultAppearance] = useState<ParticleAppearance>('field');
  const [resultGridVisible, setResultGridVisible] = useState(false);
  const [resultOctreeGrid, setResultOctreeGrid] = useState<{
    jobId: string;
    frameIndex: number;
    grid: ComputationalGrid;
  } | null>(null);
  const [exportingVideo, setExportingVideo] = useState(false);
  const [legendPosition, setLegendPosition] = useState({ left: 27, top: 3 });
  const [resultBackground, setResultBackground] = useState(() => themeDefaultDisplay().background);
  const [width, setWidth] = useState(readStoredWidth);
  const [availableWidth, setAvailableWidth] = useState(window.innerWidth - 260);
  const availableWidthRef = useRef(availableWidth);
  availableWidthRef.current = availableWidth;
  const navContextRef = useRef(navContext);
  navContextRef.current = navContext;
  const [isDragging, setIsDragging] = useState(false);
  const [stateReady, setStateReady] = useState(Boolean(modelingSignal?.active));
  const [restoreError, setRestoreError] = useState<'unbound' | 'failed' | null>(null);
  const [restoreAttempt, setRestoreAttempt] = useState(0);
  const [directory, setDirectory] = useState<string | null>(null);
  const handledModelingTrigger = useRef(0);
  useEffect(() => {
    if (!modelingSignal?.active || hidden) return;
    if (modelingSignal.triggerCount > handledModelingTrigger.current) {
      handledModelingTrigger.current = modelingSignal.triggerCount;
      setStateReady(true);
      setTab('model');
      const wasRightOpen = openRef.current;
      setOpen(true);

      const entry = modelingReplies.get(sessionId) ?? { collapsedInCurrentReply: false };
      if (!wasRightOpen && !entry.collapsedInCurrentReply) {
        entry.collapsedInCurrentReply = true;
        modelingReplies.set(sessionId, entry);
        const nav = navContextRef.current;
        const wasNavExpanded = Boolean(nav?.isNavExpanded);
        const currentNavWidth = nav?.navWidth ?? NAV_DIMENSIONS.NAV_WIDTH;
        const currentRowWidth = availableWidthRef.current;
        const postRailRowWidth =
          currentRowWidth +
          (wasNavExpanded ? Math.max(0, currentNavWidth - NAV_DIMENSIONS.RAIL_WIDTH) : 0);
        const targetMaxWidth = Math.max(
          MIN_WORKSPACE_WIDTH,
          postRailRowWidth - MIN_CHAT_PANE_WIDTH
        );
        const targetWidth = clampWidth(
          Math.round(postRailRowWidth * MODELING_AUTO_WORKSPACE_RATIO),
          targetMaxWidth
        );
        if (wasNavExpanded && typeof nav?.setIsNavExpanded === 'function') {
          nav.setIsNavExpanded(false);
        }
        setWidth(targetWidth);
      }
    }
  }, [modelingSignal, hidden, sessionId]);
  const { state: workflow } = useWorkflow(directory);
  const registered = workflow?.nativeResultView;
  const selection = independentCad && registered && (!resultJob || registered.jobId === resultJob)
    ? registered : undefined;
  const seriesJob = independentCad ? selection?.jobId ?? resultJob : null;
  const seriesRequest = useRef(0);
  const [seriesError, setSeriesError] = useState(false);
  useEffect(() => {
    const { readResults, releaseFrames } = window.electron?.precisionCad ?? {};
    if (hidden || !independentCad || !directory || !sessionId || !readResults) return;
    let current = true;
    const request = ++seriesRequest.current;
    const viewer = window.crypto.randomUUID();
    setSeriesError(false);
    const unavailable = () => {
      setImported(null);
      setSeriesError(true);
    };
    const pendingRead = readResults(directory, sessionId, seriesJob, viewer, selection?.manifestRevision);
    void pendingRead.then((series) => {
      if (!current || request !== seriesRequest.current) return;
      if (seriesJob && (!series || series.job_id !== seriesJob ||
          (selection?.manifestRevision && selection.manifestRevision !== series.manifest_revision))) {
        unavailable();
        return;
      }
      if (series) {
        const nativeFields = selection?.fieldSelection ? {
          revision: selection.revision,
          keys: resolveNativeFields(selection.fieldSelection, series.selected_frame_path, series.selectedSample),
        } : undefined;
        setImported((existing) =>
          existing?.directory === directory &&
          existing.selection === selection?.revision &&
          existing.series.selected_frame_path === series.selected_frame_path &&
          existing.series.job_id === series.job_id &&
          existing.series.manifest_revision === series.manifest_revision &&
          existing.series.frames.length === series.frames.length &&
          existing.series.frames.every((frame, i) => frame.path === series.frames[i].path)
            ? existing
            : { directory, series, selection: selection?.revision, nativeFields }
        );
        const hasNewCompletedJob =
          Boolean(series.job_id) && saved?.tab === 'model' && saved?.jobId !== series.job_id;
        if (selection || resultJob || !saved || hasNewCompletedJob) {
          setOpen(true);
          setTab('result');
          setStateReady(true);
        }
      }
    }).catch(() => {
      if (current && request === seriesRequest.current && seriesJob) unavailable();
    });
    return () => {
      current = false;
      releaseFrames?.(viewer);
    };
  }, [hidden, independentCad, directory, sessionId, saved, resultJob, seriesJob, selection?.revision, selection?.manifestRevision]);
  useEffect(() => {
    const req = window.electron?.precisionCad?.request;
    if (!independentCad || !directory || !sessionId || !req || saved || resultJob) return;
    let current = true;
    void req(directory, sessionId, { action: 'workspace_state' })
      .then((reply) => {
        if (
          current &&
          reply.ok &&
          'documents' in reply.result &&
          (reply.result.documents.length > 0 ||
            (reply.result.datasets?.length ?? 0) > 0 ||
            reply.result.live_status?.status === 'running')
        ) {
          setOpen(true);
          setStateReady(true);
          setImported((existing) => {
            if (!existing) setTab('model');
            return existing;
          });
        }
      })
      .catch(() => {
        // Ignore transient workspace_state probe failures on restore.
      });
    return () => {
      current = false;
    };
  }, [independentCad, directory, sessionId, saved, resultJob]);
  const [precisionCadOpen, setPrecisionCadOpen] = useState(false);
  const [cadView, setCadView] = useState<CadViewTarget | null>(null);
  const [renderedCad, setRenderedCad] = useState<{ documentId: string; revision: number | string } | null>(null);
  useEffect(() => {
    const api = window.electron?.precisionCad;
    if (!api) return;
    let current = true;
    void Promise.all([
      api.available().catch(() => false),
      api.independent?.().catch(() => true) ?? false,
    ]).then(([available, independent]) => {
      if (current) setCadRuntime({ available, independent });
    });
    return () => { current = false; };
  }, []);
  const legacyGeometry = useNativeGeometryState(usesLegacyCad ? directory : null);
  const nativeGeometry = usesLegacyCad ? legacyGeometry : null;
  const nativeGeometryRef = useRef({ directory, state: nativeGeometry });
  nativeGeometryRef.current = { directory, state: nativeGeometry };
  const [nativeViewReady, setNativeViewReady] = useState(false);
  const nativeGeometryPresent = hasNativeGeometry(nativeGeometry);
  const nativeObservedRef = useRef(false);
  const nativeTaskRef = useRef('');
  const [backend, setBackend] = useState<'mpm' | 'compute'>('mpm');
  const [restoredResultSource, setRestoredResultSource] = useState<{
    sessionId: string;
    directory: string;
    backend: 'mpm' | 'compute';
    jobId: string | null;
    integration: boolean;
  } | null>(null);
  const resultSourceCurrent =
    restoredResultSource?.sessionId === sessionId &&
    restoredResultSource.directory === directory &&
    restoredResultSource.backend === backend &&
    restoredResultSource.jobId === jobId;
  const legacyResultFramesEnabled = resultSourceCurrent && (independentCad || !restoredResultSource?.integration);
  const workspace = currentNativeWorkspace(nativeGeometry, directory);
  const nativeWorkspaceEnabled =
    nativeGeometryPresent &&
    (!resultJob || nativeResult) &&
    usesNativeWorkspace(nativeGeometry, directory, backend, jobId);
  const showNativeTab = nativeWorkspaceEnabled && !(precisionCadOpen && cadRuntime?.available && tab === 'model');
  const displayedTab: WorkspaceTab = showNativeTab
    ? workspace?.mode === 'post'
      ? 'result'
      : 'model'
    : tab;
  const [modeRequest, setModeRequest] = useState<{
    mode: NativeWorkspaceMode;
    revision: number;
    runtime: string;
  } | null>(null);
  const [modeError, setModeError] = useState(false);
  const isZh = (intl.locale ?? '').toLowerCase().startsWith('zh');
  const linkSequence = useRef(0);
  const [pendingLink, setPendingLink] = useState<{
    directory: string;
    sessionId: string;
    request: { identity: string; layer: 'grid' | 'particles'; nonce: number };
  } | null>(null);
  const showWorkspace = useCallback((next: WorkspaceTab, cad?: CadViewTarget) => {
    linkSequence.current++;
    setPendingLink(null);
    setCadView(cad ?? null);
    setPrecisionCadOpen(Boolean(cad));
    setStateReady(true);
    setTab(next);
    setOpen(true);
  }, []);
  useEffect(() => {
    if (hidden) return;
    const onOpenWorkspace = (event: Event) => {
      const detail = (event as CustomEvent<{
        sessionId?: string; tab?: WorkspaceTab; cad?: CadViewTarget;
      }>).detail;
      if (detail?.sessionId && detail.sessionId !== sessionId) return;
      markCadInteraction(sessionId);
      const next = detail?.tab === 'result' ? 'result' : 'model';
      showWorkspace(next, next === 'model' ? detail?.cad : undefined);
    };
    window.addEventListener(AppEvents.OPEN_SIMULATION_WORKSPACE, onOpenWorkspace);
    return () => window.removeEventListener(AppEvents.OPEN_SIMULATION_WORKSPACE, onOpenWorkspace);
  }, [hidden, sessionId, showWorkspace]);
  const discreteView = pendingLink && pendingLink.directory === directory &&
    pendingLink.sessionId === sessionId && !hidden && open &&
    (usesLegacyCad || displayedTab === 'model') ? pendingLink.request : null;
  useEffect(() => {
    if (!discreteView) setPendingLink(null);
  }, [discreteView]);
  useEffect(() => {
    const openDiscrete = async (event: Event) => {
      const value = (event as CustomEvent<{ sessionId: string; identity: string; layer: 'grid' | 'particles' }>).detail;
      if (hidden || value?.sessionId !== sessionId || !sessionId ||
          typeof value.identity !== 'string' || (value.layer !== 'grid' && value.layer !== 'particles')) return;
      const unavailable = () => toastError({
        title: isZh ? '离散预览' : 'Discretization preview',
        msg: previewUnavailable(isZh),
      });
      if (!directory) {
        unavailable();
        return;
      }
      const nonce = ++linkSequence.current;
      // Do not reveal another dataset when a historical link opens a closed workspace.
      if (!usesLegacyCad && (!open || displayedTab !== 'model') && value.identity.startsWith('validation-')) {
        const reply = await window.electron.precisionCad.request(directory, sessionId, { action: 'workspace_state' })
          .catch(() => null);
        if (nonce !== linkSequence.current) return;
        const target = reply?.ok && 'documents' in reply.result
          ? resolvePreview(reply.result.datasets ?? [], { identity: value.identity })
          : undefined;
        const metadata = target && await window.electron.precisionCad.request(directory, sessionId, {
          action: 'get_discretization_preview',
          document_id: target.document_id,
          expected_revision: target.revision,
          manifest_path: target.manifest_path,
          metadata_only: true,
        }).catch(() => null);
        if (nonce !== linkSequence.current) return;
        if (!metadata?.ok || !('preview' in metadata.result)) {
          unavailable();
          return;
        }
      }
      markCadInteraction(sessionId);
      setCadView(null);
      setPrecisionCadOpen(false);
      setOpen(true);
      setStateReady(true);
      setTab('model');
      setPendingLink({ directory, sessionId, request: { identity: value.identity, layer: value.layer, nonce } });
    };
    window.addEventListener('particraft:discrete-view', openDiscrete);
    return () => {
      linkSequence.current++;
      window.removeEventListener('particraft:discrete-view', openDiscrete);
    };
  }, [directory, displayedTab, hidden, isZh, open, sessionId, usesLegacyCad]);
  useEffect(() => {
    if (!usesLegacyCad || !discreteView || !directory || !nativeViewReady || hidden ||
        nativeGeometry?.engine?.active_directory !== directory) return;
    setPendingLink(null);
    void window.electron.geometry.command(directory, { action: 'open_discrete_view', ...discreteView })
      .catch((error) => window.electron.showMessageBox({
        type: 'error', title: '无法打开离散预览', message: String(error.message ?? error),
      }));
  }, [directory, discreteView, hidden, nativeViewReady, nativeGeometry?.engine?.active_directory, usesLegacyCad]);
  const handledJobResult = useRef<string | null>(null);
  useEffect(() => {
    if (!resultJob) {
      handledJobResult.current = null;
      return;
    }
    setCadView(null);
    setPrecisionCadOpen(false);
    setOpen(true);
    setStateReady(true);
    if (!nativeResult) setTab('result');
  }, [resultJob, nativeResult]);
  useEffect(() => {
    if (!resultJob || !nativeResult || !directory || !nativeViewReady || hidden ||
        nativeGeometry?.engine?.active_directory !== directory ||
        handledJobResult.current === resultJob) return;
    handledJobResult.current = resultJob;
    setModeError(false);
    void window.electron.geometry.command(directory, { action: 'open_job_result', job_id: resultJob })
      .then((result) => { if (!result.ok) setModeError(true); })
      .catch(() => setModeError(true));
  }, [resultJob, nativeResult, directory, hidden, nativeViewReady, nativeGeometry?.engine?.active_directory]);
  const modePending = Boolean(workspace?.pending || modeRequest);
  const resultNotices =
    nativeWorkspaceEnabled && displayedTab === 'result' && workspace?.available
      ? Array.from(
          new Set(
            [...(workspace.warnings ?? []), workspace.rigid_diagnostics?.message].filter(
              (value): value is string => typeof value === 'string' && value.trim().length > 0
            )
          )
        )
      : [];
  useEffect(() => {
    if (!modeRequest) return;
    const runtime = `${nativeGeometry?.engine?.runtime_id}:${nativeGeometry?.engine?.pid}`;
    if (modeRequest.runtime !== runtime) {
      setModeRequest(null);
      setModeError(true);
      return;
    }
    if (!workspace) return;
    if (
      workspace.mode === modeRequest.mode ||
      workspace.error ||
      (!workspace.pending && workspace.revision > modeRequest.revision)
    ) {
      setModeRequest(null);
      setModeError(Boolean(workspace.error));
    }
  }, [workspace, modeRequest, nativeGeometry?.engine?.runtime_id, nativeGeometry?.engine?.pid]);
  const chooseTab = useCallback(
    async (next: WorkspaceTab) => {
      markCadInteraction(sessionId);
      linkSequence.current++;
      setCadView(null);
      if (next === 'result') setPrecisionCadOpen(false);
      if (!nativeWorkspaceEnabled) {
        setTab(next);
        return;
      }
      if (!directory || !window.electron?.geometry) return;
      const mode = next === 'model' ? 'pre' : 'post';
      if (modeRequest?.mode === mode) return;
      if (workspace?.mode === mode && !workspace.pending && !modeRequest) return;
      setModeError(false);
      setModeRequest({
        mode,
        revision: workspace?.revision ?? -1,
        runtime: `${nativeGeometry?.engine?.runtime_id}:${nativeGeometry?.engine?.pid}`,
      });
      try {
        const response = await window.electron.geometry.command(directory, {
          action: 'workspace_mode',
          mode,
          request_id: window.crypto.randomUUID(),
        });
        if (!response.ok) {
          setModeRequest(null);
          setModeError(true);
        }
      } catch {
        setModeRequest(null);
        setModeError(true);
      }
    },
    [
      directory,
      sessionId,
      nativeWorkspaceEnabled,
      modeRequest,
      workspace,
      nativeGeometry?.engine?.runtime_id,
      nativeGeometry?.engine?.pid,
    ]
  );
  const [domain, setDomain] = useState<ComputationalDomain>();
  const handledNativeResultRevision = useRef<number | null>(null);
  useEffect(() => {
    const request = workflow?.nativeResultView;
    if (!cadRuntime || !request || handledNativeResultRevision.current === request.revision) return;
    handledNativeResultRevision.current = request.revision;
    setPrecisionCadOpen(false);
    setCadView(null);
    setStateReady(true);
    setOpen(true);
    if (independentCad) setTab('result');
  }, [workflow?.nativeResultView, independentCad, cadRuntime]);
  const [highlightedFaces, setHighlightedFaces] = useState<number[]>([]);
  const [highlightRevision, setHighlightRevision] = useState<number | null>(null);
  const [particleSetId, setParticleSetId] = useState<string | null>(null);
  const [initialCloud, setInitialCloud] = useState<PointCloud | undefined>();
  const [previewValidationId, setPreviewValidationId] = useState<string | null>(null);
  const asideRef = useRef<HTMLElement>(null);
  const loadedJobScopeRef = useRef('');
  const workspaceBudgetScopeRef = useRef(`workspace:${crypto.randomUUID()}`);
  const prefetchScopeRef = useRef('');
  const resultCanvasRef = useRef<HTMLCanvasElement | null>(null);
  const selectedFrameRef = useRef(selectedFrame);
  const loadedFrameKeyRef = useRef(loadedFrameKey);
  const frameIsCurrentRef = useRef(false);
  const currentFrameRef = useRef<ParticleFrame | null>(null);
  const exportCancelRef = useRef<(() => void) | null>(null);
  const exportScopeRef = useRef(0);
  useEffect(() => {
    exportScopeRef.current += 1;
    return () => {
      // A view/source change invalidates this export, including its deferred
      // frame restoration. It must not reclaim a different result or chat.
      exportScopeRef.current += 1;
      exportCancelRef.current?.();
    };
  }, [
    directory,
    backend,
    jobId,
    selectedPhase,
    selectedField,
    nativeWorkspaceEnabled,
    displayedTab,
    open,
    hidden,
  ]);
  const selectionRef = useRef(selectProject);
  selectionRef.current = selectProject;
  const chatPaneFloor =
    availableWidth >= MIN_WORKSPACE_WIDTH + MIN_CHAT_PANE_WIDTH
      ? MIN_CHAT_PANE_WIDTH
      : HALF_SCREEN_MIN_CHAT_WIDTH;
  const maxWorkspaceWidth = Math.max(MIN_WORKSPACE_WIDTH, availableWidth - chatPaneFloor);
  const effectiveWidth = Math.min(width, Math.max(0, availableWidth - chatPaneFloor));
  const canOpen = availableWidth >= HALF_SCREEN_MIN_AVAILABLE_WIDTH;
  useEffect(() => {
    if (!nativeGeometry) return;
    const first = !nativeObservedRef.current;
    const identity =
      workspace?.display_request ??
      nativeGeometry.task?.task_id ??
      nativeGeometry.document?.documents.map((document) => document.path).join('|') ??
      '';
    if (nativeGeometryPresent && (first || identity !== nativeTaskRef.current)) {
      setStateReady(true);
      if (!first || saved?.open !== false || (workspace?.pending && workspace?.display_request))
        setOpen(true);
    }
    nativeObservedRef.current = true;
    nativeTaskRef.current = identity;
  }, [nativeGeometry, nativeGeometryPresent, saved, workspace]);
  const handleLegendPointerDown = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.stopPropagation();
    const handle = event.currentTarget;
    const wrapper = handle.parentElement;
    const container = wrapper?.parentElement;
    if (!wrapper || !container) return;
    const containerRect = container.getBoundingClientRect();
    const wrapperRect = wrapper.getBoundingClientRect();
    const startX = event.clientX;
    const startY = event.clientY;
    const initialLeft = wrapperRect.left - containerRect.left;
    const initialTop = wrapperRect.top - containerRect.top;
    const move = (moveEvent: { clientX: number; clientY: number }) => {
      // The legend remains freely movable across the render area. The view
      // controls use a higher stacking layer, so they cover the legend when
      // the two overlays intersect instead of being covered by it.
      const maxLeft = Math.max(0, containerRect.width - wrapperRect.width);
      const maxTop = Math.max(0, containerRect.height - wrapperRect.height);
      const left = Math.min(maxLeft, Math.max(0, initialLeft + moveEvent.clientX - startX));
      const top = Math.min(maxTop, Math.max(0, initialTop + moveEvent.clientY - startY));
      setLegendPosition({
        left: containerRect.width ? (left / containerRect.width) * 100 : 27,
        top: containerRect.height ? (top / containerRect.height) * 100 : 3,
      });
    };
    const stop = () => {
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', stop);
      window.removeEventListener('pointercancel', stop);
    };
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', stop, { once: true });
    window.addEventListener('pointercancel', stop, { once: true });
  }, []);
  // Row 8: Preserve user's explicit left navigation sidebar state instead of auto-collapsing during tasks.

  useEffect(() => {
    if (!sessionId || !window.electron?.projects || !cadRuntime) return;
    const controller = new AbortController();
    let timer: number | undefined;
    let revision: unknown;
    let geometryId: unknown;
    let initialized = false;
    let continuePolling = true;
    const poll = async (directory: string) => {
      try {
        const currentWorkflow = await window.electron.workflow.read(directory);
        const native = resultJob
          ? resultBackend === 'compute'
          : currentWorkflow.solver && currentWorkflow.solver.adapter !== 'mpm';
        let publication: NativeGeometryState | null | undefined;
        if (!native && usesLegacyCad) {
          // Native publications own the new MPM workspace. In particular, do
          // not restore its cached identifiers through the retired HTTP model
          // endpoints. Read the initial publication before the hook's first
          // render; subsequent native polling stays with that dedicated hook.
          const snapshot = nativeGeometryRef.current;
          publication =
            (snapshot.directory === directory ? snapshot.state : null) ??
            (await window.electron.geometry?.state(directory));
          if (controller.signal.aborted) return;
          if (
            publication &&
            (nativeResult || (!resultJob && usesNativeWorkspace(publication, directory, 'mpm', saved?.jobId ?? null)))
          ) {
            continuePolling = false;
            setBackend('mpm');
            setStateReady(true);
            setRestoreError(null);
            return;
          }
        }
        const state = native
          ? await window.electron.compute.state(
              directory,
              typeof revision === 'string' ? revision : undefined
            )
          : await window.electron.projects.readState(
              directory,
              typeof revision === 'string' ? revision : undefined
            );
        if (controller.signal.aborted) return;
        setBackend(native ? 'compute' : 'mpm');
        if (state.revision !== revision || !initialized) {
          const nextGeometryId = typeof state.geometry_id === 'string' ? state.geometry_id : null;
          const nextJobId = resultJob && !nativeResult
            ? resultJob
            : typeof state.job_id === 'string' ? state.job_id : null;
          const integrationWorkspace =
            !native &&
            isIntegrationSolverWorkspace(state, directory, {
              directory,
              jobIds: publication?.integration_job_ids ?? [],
            });
          setRestoredResultSource({
            sessionId,
            directory,
            backend: native ? 'compute' : 'mpm',
            jobId: nextJobId,
            integration: integrationWorkspace,
          });
          setDomain(
            native || integrationWorkspace
              ? undefined
              : (state.computational_domain as ComputationalDomain | undefined)
          );
          if (integrationWorkspace) {
            // Public-profile input/jobs do not imply a native CAD publication.
            // Restore their job state without asking the retired model service
            // to invent geometry, or showing a cache from an earlier input.
            setActiveCase(null);
          } else if (resultJob && !nativeResult) {
            setActiveCase(null);
          } else if (nextGeometryId && (nextGeometryId !== geometryId || !initialized)) {
            // Read only the geometry explicitly bound to this directory. Never
            // choose a model from an owner-wide list, title or timestamp.
            const cached = state.geometry as { geometry?: SimulationGeometry } | undefined;
            let geometry = cached?.geometry;
            if (!native) {
              try {
                // Old session caches predate surface meshes and physical units.
                // Prefer the service's upgraded record; cache is offline fallback.
                geometry = await simulationRequest<SimulationGeometry>(
                  '/tools/get_geometry_artifact',
                  { geometry_id: nextGeometryId },
                  controller.signal
                );
              } catch (error) {
                if (!geometry || controller.signal.aborted) throw error;
              }
            }
            if (!geometry) throw new Error('当前对话的几何记录不可用');
            if (controller.signal.aborted) return;
            setActiveCase({
              case_id: nextGeometryId,
              geometry: { ...geometry, geometry_id: nextGeometryId },
            });
            if (nextGeometryId !== geometryId && (initialized || saved?.open !== false)) {
              setOpen(true);
              setTab(initialized ? 'model' : (saved?.tab ?? 'model'));
            }
          } else if (!nextGeometryId) {
            if (nextJobId && !native && !resultJob) {
              const geometry = await simulationRequest<SimulationGeometry>(
                '/tools/get_geometry_artifact',
                { job_id: nextJobId },
                controller.signal
              );
              if (controller.signal.aborted) return;
              setActiveCase({ case_id: nextJobId, geometry });
            } else setActiveCase(null);
          }
          setJobId(nextJobId);
          setParticleSetId(
            !integrationWorkspace && typeof state.particle_set_id === 'string'
              ? state.particle_set_id
              : null
          );
          setPreviewValidationId(
            !integrationWorkspace && typeof state.preview_validation_id === 'string'
              ? state.preview_validation_id
              : null
          );
          geometryId = integrationWorkspace ? null : nextGeometryId;
          revision = state.revision;
          initialized = true;
          setStateReady(true);
          setRestoreError(null);
        }
      } catch (error) {
        if (!controller.signal.aborted) {
          setRestoreError('failed');
          console.warn('无法恢复当前对话视图', error);
          // A retired resource cannot recover through an identical request.
          // The visible retry control or a source change starts a fresh read.
          if (error instanceof SolverRequestError && error.status === 410) continuePolling = false;
        }
      } finally {
        if (!controller.signal.aborted && continuePolling)
          timer = window.setTimeout(() => void poll(directory), 1000);
      }
    };
    void acpGetSessionListItem(sessionId)
      .then(async (session) => {
        const workspace = await window.electron.projects.resolve(session.workingDir);
        if (controller.signal.aborted) return;
        if (!workspace || workspace.sessionId !== sessionId) {
          setRestoreError('unbound');
          return;
        }
        selectionRef.current(workspace.project);
        setDirectory(workspace.path);
        await poll(workspace.path);
      })
      .catch((error) => {
        if (!controller.signal.aborted) {
          setRestoreError('failed');
          console.warn('无法定位对话工作目录', error);
        }
      });
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [sessionId, saved, workflow?.solver?.id, restoreAttempt, nativeWorkspaceEnabled, resultJob, resultBackend, nativeResult, cadRuntime, usesLegacyCad]);

  useEffect(() => {
    const controller = new AbortController();
    setInitialCloud(undefined);
    const route = particleSetId
      ? `/v1/particle-sets/${encodeURIComponent(particleSetId)}/preview`
      : previewValidationId
        ? `/v1/validations/${encodeURIComponent(previewValidationId)}/particles?format=binary`
        : null;
    if (route)
      void loadPointCloud(route, controller.signal)
        .then((cloud) => {
          if (!controller.signal.aborted) setInitialCloud(cloud);
        })
        .catch((error) => {
          if (!controller.signal.aborted) console.warn('粒子预览读取失败', error);
        });
    return () => controller.abort();
  }, [particleSetId, previewValidationId]);

  const displayGeometryId = workflow?.display?.geometryId;
  const displayRegionKey = JSON.stringify(workflow?.display?.regionIds ?? []);
  const displayParticles = workflow?.display?.particles ?? false;
  const displayRevision = workflow?.display?.revision;
  const handledDisplayRevision = useRef<number | null>(null);
  useEffect(() => {
    // Rehydrate overlays without replaying an already displayed AI command over
    // the user's saved tab, collapsed state, or particle visibility.
    if (workflow && handledDisplayRevision.current === null)
      handledDisplayRevision.current = workflow.displayedRevision ?? -1;
  }, [workflow]);
  useEffect(() => {
    const controller = new AbortController();
    setHighlightedFaces([]);
    setHighlightRevision(null);
    const display =
      displayGeometryId && displayRevision !== undefined
        ? {
            geometryId: displayGeometryId,
            regionIds: JSON.parse(displayRegionKey) as string[],
            particles: displayParticles,
            revision: displayRevision,
          }
        : null;
    if (display && display.geometryId === activeCase?.case_id && !workflow?.editing) {
      void Promise.all(
        display.regionIds.map((id) =>
          solverRequest<{ geometry_id: string; face_ids: number[] }>(
            'GET',
            `/v1/regions/${encodeURIComponent(id)}`,
            undefined,
            controller.signal
          )
        )
      )
        .then((regions) => {
          if (
            controller.signal.aborted ||
            regions.some((region) => region.geometry_id !== display.geometryId)
          )
            return;
          setHighlightedFaces([...new Set(regions.flatMap((region) => region.face_ids))]);
          setHighlightRevision(display.revision);
          const isNewCommand = display.revision > (handledDisplayRevision.current ?? -1);
          handledDisplayRevision.current = display.revision;
          if (isNewCommand || !saved) setShowParticles(display.particles);
          if (isNewCommand) {
            if (display.particles) setSurfaceMode('translucent');
            setOpen(true);
            setTab('model');
          }
        })
        .catch((error) => {
          if (!controller.signal.aborted) console.warn('选区加载失败', error);
        });
    }
    return () => controller.abort();
  }, [
    displayGeometryId,
    displayRegionKey,
    displayParticles,
    displayRevision,
    workflow?.editing,
    activeCase?.case_id,
    saved,
  ]);

  const modelViewKey =
    activeCase && workflow?.display
      ? `${activeCase.case_id}:${workflow.display.revision}:${highlightRevision ?? ''}:${showParticles}:${surfaceMode}:${highlightedFaces.join(',')}`
      : '';
  const selectedFrameKey =
    jobId && job?.status === 'completed'
      ? frameRequestKey(jobId, selectedPhase, selectedFrame)
      : '';
  const frameIsCurrent = isRenderedFrameCurrent(
    frame?.frame_index,
    selectedFrame,
    loadedFrameKey,
    selectedFrameKey
  );
  const frameCount = manifest?.frames?.length ?? 0;
  selectedFrameRef.current = selectedFrame;
  loadedFrameKeyRef.current = loadedFrameKey;
  frameIsCurrentRef.current = frameIsCurrent;
  const currentFrame = frameIsCurrent ? frame : null;
  currentFrameRef.current = currentFrame;
  const catalog = useMemo(() => resultCatalog(manifest ?? {}, selectedPhase), [manifest, selectedPhase]);
  const resultPreview = useMemo(() => catalog.rigidOnly ? rigidPreview(frame, selectedField) : { frame },
    [catalog.rigidOnly, frame, selectedField]);
  const fieldGroups = useMemo(() => buildFieldGroups(catalog.fields), [catalog]);
  const parsedSelectedField = parseVectorFieldKey(selectedField);
  const selectedFieldGroup =
    fieldGroups.find((group) =>
      group.vector ? parsedSelectedField?.group === group.id : group.id === selectedField
    );
  const selectedDirection = selectedFieldGroup?.vector
    ? (parsedSelectedField?.component ?? 'magnitude')
    : null;
  const resultViewKey = `${selectedFrameKey}:${selectedField}:${resultAppearance}`;

  const handleResultCanvasReady = useCallback((canvas: HTMLCanvasElement | null) => {
    resultCanvasRef.current = canvas;
  }, []);

  const exportResultVideo = useCallback(
    async (
      format: VideoExportFormat,
      speed: number,
      resolution: VideoExportResolution = 'source',
      targetPath?: string
    ): Promise<string | null> => {
      if (exportingVideo || frameCount < 2 || !resultCanvasRef.current) {
        if (targetPath) throw new Error('当前结果没有足够的时间帧可导出');
        return null;
      }
      const unavailable = async (message: string): Promise<null> => {
        if (targetPath) throw new Error(message);
        await window.electron.showMessageBox({ type: 'error', title: '无法导出视频', message });
        return null;
      };
      speed = Math.min(10, Math.max(0.1, Number(speed) || 1));
      const fallbackTimeUnit = currentFrameRef.current?.time_unit;
      const canvas = resultCanvasRef.current;
      const needsRecorder = format === 'webm';
      if (format === 'mp4' && typeof VideoEncoder === 'undefined') {
        return unavailable('当前环境不支持 MP4 逐帧编码。');
      }
      if (needsRecorder && typeof MediaRecorder === 'undefined') {
        return unavailable('当前环境不支持视频编码。');
      }
      const mimeCandidates = ['video/webm;codecs=vp9', 'video/webm;codecs=vp8', 'video/webm'];
      const mimeType = needsRecorder
        ? mimeCandidates.find((candidate) => MediaRecorder.isTypeSupported(candidate))
        : undefined;
      if (needsRecorder && !mimeType) {
        return unavailable('当前环境不支持 WebM 视频编码。');
      }
      const exportScope = exportScopeRef.current;
      const originalFrame = selectedFrameRef.current;
      // Record a compositor canvas so the exported movie contains the same
      // time label and field scale as the viewer while keeping its controls out.
      const outputCanvas = document.createElement('canvas');
      const targetHeight =
        resolution === 'source' ? canvas.height : Number.parseInt(resolution, 10);
      const aspect = canvas.width / Math.max(1, canvas.height);
      outputCanvas.height = Math.max(1, targetHeight || canvas.height);
      outputCanvas.width = Math.max(1, Math.round(outputCanvas.height * aspect));
      // AVC 4:2:0 requires even dimensions.
      if (format === 'mp4') {
        outputCanvas.width += outputCanvas.width % 2;
        outputCanvas.height += outputCanvas.height % 2;
      }
      const outputContext = outputCanvas.getContext('2d');
      if (!outputContext) return unavailable('无法创建视频导出画布。');
      if (needsRecorder && typeof outputCanvas.captureStream !== 'function') {
        return unavailable('当前环境不支持画布视频录制。');
      }
      const pixelScale = canvas.width / Math.max(1, canvas.clientWidth || canvas.width);
      const outputScale = outputCanvas.width / Math.max(1, canvas.width);
      const overlayScale = pixelScale * outputScale;
      const drawComposite = () => {
        renderCanvasNow(canvas);
        outputContext.clearRect(0, 0, outputCanvas.width, outputCanvas.height);
        outputContext.drawImage(canvas, 0, 0, outputCanvas.width, outputCanvas.height);
        const frameForOverlay = currentFrameRef.current;
        outputContext.save();
        const overlayPalette = viewportPalette(resultBackground);
        if (Number.isFinite(frameForOverlay?.time)) {
          const stampX = 14 * overlayScale;
          const stampY = 12 * overlayScale;
          outputContext.fillStyle = overlayPalette.accent;
          outputContext.fillRect(stampX, stampY, 2 * overlayScale, 11 * overlayScale);
          outputContext.font = `600 ${12 * overlayScale}px ui-monospace, SFMono-Regular, Menlo, monospace`;
          outputContext.fillStyle = overlayPalette.text;
          outputContext.fillText(
            `T = ${intl.formatNumber(frameForOverlay?.time as number, { minimumFractionDigits: 3, maximumFractionDigits: 3 })} ${frameForOverlay?.time_unit ?? 's'}`,
            stampX + 6 * overlayScale,
            stampY + 10 * overlayScale
          );
        }
        if (resultAppearance === 'field' && frameForOverlay) {
          const range =
            frameForOverlay.ranges?.[selectedField] ??
            frameForOverlay.cloud?.ranges[selectedField] ??
            fieldRange(frameForOverlay.points, selectedField);
          if (range) {
            const x = (legendPosition.left / 100) * outputCanvas.width;
            const y = (legendPosition.top / 100) * outputCanvas.height;
            const width = outputCanvas.width * 0.65;
            const vector = parseVectorFieldKey(selectedField);
            const fieldLabel =
              selectedField in i18n
                ? intl.formatMessage(i18n[selectedField as keyof typeof i18n])
                : (manifest?.fields?.find((item) => item.key === selectedField)?.label ??
                  selectedField);
            const title = vector
              ? `${vector.group === 'displacement' ? '位移' : '速度'}${vector.component === 'magnitude' ? '' : ` ${vector.component.toUpperCase()}`}`
              : fieldLabel;
            outputContext.textAlign = 'left';
            outputContext.font = `600 ${11.5 * overlayScale}px system-ui, -apple-system, sans-serif`;
            outputContext.fillStyle = overlayPalette.text;
            outputContext.fillText(title, x, y + 11 * overlayScale);
            const barY = y + 16 * overlayScale;
            const barH = 6 * overlayScale;
            const gradient = outputContext.createLinearGradient(x, 0, x + width, 0);
            FIELD_COLORS.forEach((color, colorIndex) =>
              gradient.addColorStop(colorIndex / (FIELD_COLORS.length - 1), color)
            );
            outputContext.fillStyle = gradient;
            outputContext.fillRect(x, barY, width, barH);
            if (typeof outputContext.strokeRect === 'function') {
              outputContext.strokeStyle = overlayPalette.barStroke;
              outputContext.strokeRect(x, barY, width, barH);
            }
            const span = range[1] - range[0];
            const fractions = span === 0 ? [0] : [0, 0.25, 0.5, 0.75, 1];
            for (const f of fractions) {
              const tickX = x + width * f;
              const isMajor = f === 0 || f === 0.5 || f === 1;
              outputContext.fillStyle = isMajor ? overlayPalette.tick : overlayPalette.tickMinor;
              outputContext.fillRect(
                tickX,
                barY + barH,
                1 * overlayScale,
                (isMajor ? 4.5 : 2.5) * overlayScale
              );
            }
            outputContext.fillStyle = overlayPalette.text;
            outputContext.font = `${10 * overlayScale}px ui-monospace, SFMono-Regular, Menlo, monospace`;
            const labelY = barY + barH + 15 * overlayScale;
            outputContext.textAlign = 'left';
            outputContext.fillText(formatScaleNumber(range[0], span || 1), x, labelY);
            if (span !== 0) {
              outputContext.textAlign = 'center';
              outputContext.fillText(
                formatScaleNumber((range[0] + range[1]) / 2, span),
                x + width / 2,
                labelY
              );
              outputContext.textAlign = 'right';
              outputContext.fillText(formatScaleNumber(range[1], span), x + width, labelY);
            }
          }
        }
        outputContext.restore();
      };
      let video: ScheduledVideoEncoder | undefined;
      let stream: MediaStream | undefined;
      let recorder: MediaRecorder | undefined;
      const chunks: Blob[] = [];
      let recordingDone: Promise<Blob> | undefined;
      let requestCapturedFrame: (() => void) | undefined;
      const createRecorder = () => {
        // A capture stream starts its clock when created, even before recorder.start.
        // Create it only once the first requested result has actually been painted.
        stream = outputCanvas.captureStream(0);
        const captureTrack = stream.getVideoTracks?.()[0] as
          | (ReturnType<MediaStream['getVideoTracks']>[number] & { requestFrame: () => void })
          | undefined;
        if (typeof captureTrack?.requestFrame === 'function') {
          requestCapturedFrame = () => captureTrack.requestFrame();
        } else {
          stream.getTracks().forEach((track) => track.stop());
          stream = outputCanvas.captureStream(60);
        }
        recorder = new MediaRecorder(stream, {
          mimeType: mimeType!,
          videoBitsPerSecond: 8_000_000,
        });
        recorder.ondataavailable = (event) => {
          if (event.data.size) chunks.push(event.data);
        };
        recordingDone = new Promise<Blob>((resolve, reject) => {
          recorder!.onerror = () => reject(new Error('视频编码失败'));
          recorder!.onstop = () => resolve(new Blob(chunks, { type: mimeType }));
        });
        void recordingDone.catch(() => undefined);
      };
      const gifScale =
        resolution === 'source'
          ? Math.min(1, 800 / outputCanvas.width, 450 / outputCanvas.height)
          : 1;
      const gifCanvas = document.createElement('canvas');
      gifCanvas.width = Math.max(1, Math.round(outputCanvas.width * gifScale));
      gifCanvas.height = Math.max(1, Math.round(outputCanvas.height * gifScale));
      // ImageData is intentionally bounded so a high-resolution GIF cannot
      // consume the renderer's entire memory budget. MP4/WebM stay streamed.
      const requestedGifFrameLimit = resolution === '1080' ? 60 : 120;
      const memoryFrameLimit = Math.max(
        2,
        Math.floor(50_000_000 / Math.max(1, gifCanvas.width * gifCanvas.height))
      );
      const exportSchedule = buildCanonicalGifSchedule({
        totalFrameCount: frameCount,
        maxFrames:
          format === 'gif' ? Math.min(requestedGifFrameLimit, memoryFrameLimit) : frameCount,
        speed,
        frames: manifest?.frames,
        fallbackUnit: fallbackTimeUnit,
      });
      const exportFrames = exportSchedule.map((sample) => sample.frameIndex);
      const cumulativeEndTimes: number[] = [];
      let runningMs = 0;
      for (const sample of exportSchedule) {
        runningMs += sample.delayMs;
        cumulativeEndTimes.push(runningMs);
      }
      const gifContext = gifCanvas.getContext('2d');
      const gifFrames: globalThis.ImageData[] = [];
      let cancelled = false;
      let rejectCancellation: ((reason: Error) => void) | undefined;
      const cancellation = new Promise<never>((_, reject) => {
        rejectCancellation = reject;
      });
      // The promise is raced only while a frame or delay is pending. Attach a
      // sink as well so cancelling after the final frame cannot create an
      // unhandled rejection in Electron.
      void cancellation.catch(() => undefined);
      const cancelExport = () => {
        if (cancelled) return;
        cancelled = true;
        rejectCancellation?.(new Error('导出已取消'));
      };
      exportCancelRef.current = cancelExport;
      const waitForFrame = async (target: number) => {
        setSelectedFrame(target);
        const targetKey = frameRequestKey(jobId ?? '', selectedPhase, target);
        const deadline = window.performance.now() + 20_000;
        let animationRequest = 0;
        try {
          await Promise.race([
            new Promise<void>((resolve, reject) => {
              const poll = () => {
                if (cancelled) {
                  reject(new Error('导出已取消'));
                  return;
                }
                if (
                  selectedFrameRef.current === target &&
                  loadedFrameKeyRef.current === targetKey &&
                  frameIsCurrentRef.current
                ) {
                  resolve();
                  return;
                }
                if (window.performance.now() > deadline) {
                  reject(new Error('读取结果帧超时'));
                  return;
                }
                animationRequest = requestAnimationFrame(poll);
              };
              animationRequest = requestAnimationFrame(poll);
            }),
            cancellation,
          ]);
        } finally {
          cancelAnimationFrame(animationRequest);
        }
      };
      setExportingVideo(true);
      let recordingStarted = false;
      let recordedTime = 0;
      let activeSegmentStart = 0;
      const recorderTransition = async (
        eventName: 'start' | 'pause' | 'resume',
        action: () => void
      ) => {
        let timeout: number | undefined;
        let success: () => void;
        let failure: () => void;
        try {
          await Promise.race([
            new Promise<void>((resolve, reject) => {
              success = () => resolve();
              failure = () => reject(new Error('视频编码失败'));
              recorder!.addEventListener(eventName, success, { once: true });
              recorder!.addEventListener('error', failure, { once: true });
              timeout = window.setTimeout(
                () => reject(new Error('视频编码器状态切换超时')),
                10_000
              );
              action();
            }),
            cancellation,
          ]);
        } finally {
          window.clearTimeout(timeout);
          recorder!.removeEventListener(eventName, success!);
          recorder!.removeEventListener('error', failure!);
        }
      };
      try {
        for (const [position, frameIndex] of exportFrames.entries()) {
          await waitForFrame(frameIndex);
          let paintRequest = 0;
          try {
            await Promise.race([
              new Promise<void>((resolve) => {
                paintRequest = requestAnimationFrame(() => resolve());
              }),
              cancellation,
            ]);
          } finally {
            cancelAnimationFrame(paintRequest);
          }
          drawComposite();
          if (format === 'mp4') {
            video ??= new ScheduledVideoEncoder(outputCanvas, 8_000_000, error => rejectCancellation?.(error), format);
            await Promise.race([video.add(exportSchedule[position].delayMs), cancellation]);
            continue;
          }
          // Start recording only after the first complete frame has been
          // painted. The compositor remains unchanged until the next frame is
          // ready, so MediaRecorder never captures a cleared overlay.
          if (needsRecorder && !recorder) createRecorder();
          if (recorder && !recordingStarted) {
            await recorderTransition('start', () => {
              activeSegmentStart = window.performance.now();
              recorder!.start(100);
              recordingStarted = true;
              drawComposite();
            });
          } else if (recorder) {
            await recorderTransition('resume', () => {
              activeSegmentStart = window.performance.now();
              recorder!.resume();
              requestCapturedFrame?.();
              drawComposite();
            });
          }
          if (format === 'gif') {
            if (!gifContext) throw new Error('无法创建 GIF 编码画布');
            gifContext.clearRect(0, 0, gifCanvas.width, gifCanvas.height);
            gifContext.drawImage(outputCanvas, 0, 0, gifCanvas.width, gifCanvas.height);
            gifFrames.push(gifContext.getImageData(0, 0, gifCanvas.width, gifCanvas.height));
          }
          if (recorder) {
            // MediaRecorder uses a real clock. Pause while seeking/painting and correct
            // against cumulative S2-GIF-TIMING-V1 media time so slow reads add no drift.
            const targetTime = cumulativeEndTimes[position] ?? runningMs;
            let delayTimer: number | undefined;
            try {
              await Promise.race([
                new Promise<void>((resolve) => {
                  delayTimer = window.setTimeout(
                    resolve,
                    Math.max(
                      0,
                      targetTime - recordedTime - (window.performance.now() - activeSegmentStart)
                    )
                  );
                }),
                cancellation,
              ]);
            } finally {
              window.clearTimeout(delayTimer);
            }
            if (position + 1 < exportFrames.length) {
              await recorderTransition('pause', () => {
                recordedTime += window.performance.now() - activeSegmentStart;
                recorder!.pause();
              });
            }
          }
        }
        if (recorder && recordingStarted) recorder.stop();
        const blob = video ? video.finish(exportFrames.length) :
          format === 'gif'
            ? new Blob(
                [
                  encodeGif(
                    gifFrames,
                    exportSchedule.map((sample) => sample.delayMs)
                  ).buffer as ArrayBuffer,
                ],
                {
                  type: 'image/gif',
                }
              )
            : await recordingDone!;
        if (blob.size < 128) throw new Error('视频编码器没有产生有效文件，请改用 WebM 或 GIF 重试');
        if (cancelled) throw new Error('导出已取消');
        const extension = format === 'gif' ? 'gif' : format;
        const filterName = format === 'gif' ? 'GIF 动画' : `${format.toUpperCase()} 视频`;
        const result = targetPath
          ? { canceled: false, filePath: targetPath }
          : await window.electron.showSaveDialog({
              title: '导出结果视频',
              defaultPath: `simulation-result-${new Date().toISOString().replace(/[:.]/g, '-')}.${extension}`,
              filters: [{ name: filterName, extensions: [extension] }],
            });
        if (cancelled) throw new Error('导出已取消');
        if (!result.canceled && result.filePath) {
          const bytes = new Uint8Array(await blob.arrayBuffer());
          if (cancelled) throw new Error('导出已取消');
          const saved = await window.electron.writeBinaryFile(result.filePath, bytes);
          if (!saved) throw new Error('无法写入导出文件');
          return result.filePath;
        }
        return null;
      } catch (error) {
        if (recorder && recordingStarted && recorder.state !== 'inactive') recorder.stop();
        if (recordingStarted) await recordingDone?.catch(() => undefined);
        if (!cancelled)
          await window.electron.showMessageBox({
            type: 'error',
            title: '导出视频失败',
            message: error instanceof Error ? error.message : '导出过程中发生未知错误。',
          });
        if (targetPath) throw cancelled ? new Error('导出已取消') : error;
        return null;
      } finally {
        video?.close();
        stream?.getTracks().forEach((track) => track.stop());
        if (exportScopeRef.current === exportScope) setSelectedFrame(originalFrame);
        if (exportCancelRef.current === cancelExport) {
          exportCancelRef.current = null;
          setExportingVideo(false);
        }
      }
    },
    [
      exportingVideo,
      frameCount,
      intl,
      jobId,
      legendPosition,
      manifest,
      resultAppearance,
      resultBackground,
      selectedField,
      selectedPhase,
    ]
  );

  const confirmDisplayed = useCallback(() => {
    if (
      directory &&
      highlightRevision !== null &&
      !workflow?.editing &&
      expandedRef.current &&
      (!workflow?.display?.particles || initialCloud?.count)
    ) {
      setRenderedModelKey(modelViewKey);
      void window.electron.workflow.displayed(directory, highlightRevision);
    }
  }, [
    directory,
    highlightRevision,
    workflow?.editing,
    workflow?.display?.particles,
    initialCloud,
    modelViewKey,
  ]);
  const expandedRef = useRef(false);
  const handledResultRevision = useRef<number | null>(null);
  const handledExportRevision = useRef<number | null>(null);
  const [pendingResultRevision, setPendingResultRevision] = useState<number | null>(null);
  useEffect(() => {
    if (!workflow || !directory) return;
    if (handledResultRevision.current === null)
      handledResultRevision.current = restoredResultRevision(saved, workflow);
    const command = workflow.resultView;
    if (
      !command ||
      command.revision <= handledResultRevision.current ||
      command.backend !== backend ||
      command.jobId !== jobId
    )
      return;
    if (selectedPhase !== command.phase) {
      setSelectedPhase(command.phase);
      return;
    }
    if (!manifest || manifestKey !== `${jobId}:${command.phase}`) return;
    handledResultRevision.current = command.revision;
    if (
      !catalog.fields.some((field) => field.key === command.field) ||
      command.frame >= (manifest.frames?.length ?? 0)
    ) {
      void window.electron.workflow.resultDisplayed(
        directory,
        command.revision,
        '请求的物理量或时间帧不可用'
      );
      return;
    }
    setSelectedField(command.field);
    setSelectedFrame(command.frame);
    setOpen(true);
    setTab('result');
    setPendingResultRevision(command.revision);
  }, [workflow, directory, jobId, selectedPhase, manifest, manifestKey, backend, saved, catalog]);

  useEffect(() => {
    if (!workflow || !directory) return;
    if (handledExportRevision.current === null && workflow.resultExportReceipt?.revision != null) {
      handledExportRevision.current = workflow.resultExportReceipt.revision;
    }
    const command = workflow.resultExport;
    if (
      !command ||
      (handledExportRevision.current != null &&
        command.revision <= handledExportRevision.current) ||
      command.backend !== backend ||
      command.jobId !== jobId
    )
      return;
    if (selectedPhase !== command.phase) {
      setSelectedPhase(command.phase);
      return;
    }
    if (!manifest || manifestKey !== `${jobId}:${command.phase}` || job?.status !== 'completed')
      return;
    handledExportRevision.current = command.revision;
    setOpen(true);
    setTab('result');
    void exportResultVideo(
      command.format,
      command.speed,
      command.resolution,
      command.outputPath
    ).then(
      (outputPath) =>
        window.electron.workflow.resultExported(
          directory,
          command.revision,
          outputPath ?? undefined,
          outputPath ? undefined : '结果导出未完成或已取消'
        ),
      (error: unknown) =>
        window.electron.workflow.resultExported(
          directory,
          command.revision,
          undefined,
          error instanceof Error ? error.message : '结果视频导出失败'
        )
    );
  }, [
    workflow,
    directory,
    backend,
    jobId,
    selectedPhase,
    manifest,
    manifestKey,
    job?.status,
    exportResultVideo,
  ]);
  const confirmResultDisplayed = useCallback(() => {
    if (!currentFrame || !frameIsCurrent) return;
    // The callback is scheduled after the canvas frame, so this key means the
    // image has both the requested source data and a completed render pass.
    setRenderedResultKey(resultViewKey);
    const command = workflow?.resultView;
    if (
      directory &&
      command &&
      pendingResultRevision === command.revision &&
      expandedRef.current &&
      displayedTab === 'result' &&
      currentFrame.frame_index === command.frame &&
      selectedField === command.field &&
      selectedPhase === command.phase
    ) {
      void window.electron.workflow.resultDisplayed(
        directory,
        command.revision,
        hasResultField(currentFrame, command.field)
          ? undefined
          : '当前帧或材料没有此物理量的有效数据'
      );
      setPendingResultRevision(null);
    }
  }, [
    directory,
    workflow?.resultView,
    pendingResultRevision,
    displayedTab,
    currentFrame,
    frameIsCurrent,
    selectedField,
    selectedPhase,
    resultViewKey,
  ]);

  useEffect(() => {
    if (!sessionId || !stateReady) return;
    saveWorkspacePreference(
      workspaceStorageKey,
      JSON.stringify({
        geometryId: activeCase?.case_id,
        jobId: jobId ?? imported?.series.job_id ?? undefined,
        open,
        tab,
        selectedField,
        selectedPhase,
        selectedFrame,
        showParticles,
        surfaceMode,
        resultCommandRevision: handledResultRevision.current ?? undefined,
      } satisfies WorkspaceState)
    );
  }, [
    activeCase?.case_id,
    jobId,
    imported?.series.job_id,
    open,
    tab,
    selectedField,
    selectedPhase,
    selectedFrame,
    showParticles,
    surfaceMode,
    workspaceStorageKey,
    sessionId,
    stateReady,
  ]);

  useEffect(() => {
    const aside = asideRef.current;
    const parent = aside?.parentElement;
    if (!aside || !parent) return;
    const observer = new ResizeObserver(() => {
      const siblings = Array.from(parent.children);
      const navigation = siblings[0];
      setAvailableWidth(parent.clientWidth - (navigation?.getBoundingClientRect().width ?? 0));
    });
    observer.observe(parent);
    if (parent.firstElementChild) observer.observe(parent.firstElementChild);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    if (jobId) setSelectedPhase(saved?.jobId === jobId ? (saved?.selectedPhase ?? 'all') : 'all');
  }, [jobId, saved]);

  useEffect(() => {
    const jobScope = `${backend}:${directory ?? ''}:${jobId ?? ''}:${resultSourceCurrent ? (restoredResultSource?.integration ? 'integration' : 'legacy') : 'unresolved'}`;
    const jobChanged = loadedJobScopeRef.current !== jobScope;
    if (jobChanged) {
      loadedJobScopeRef.current = jobScope;
      setResultsPending(false);
      setJobOffline(false);
      commandGeneration.current++;
      commandPending.current = false;
      setCommand(null);
      sharedResultMemoryBudget.clearScope(workspaceBudgetScopeRef.current);
      prefetchScopeRef.current = '';
      clearPointCloudCache();
      setResultOctreeGrid(null);
      observedJob.current = null;
      setJob(null);
      setManifest(null);
      setManifestKey('');
      setFrame(null);
      setLoadedFrameKey('');
      setRenderedResultKey('');
    }
    if (!jobId || nativeWorkspaceEnabled || !resultSourceCurrent) return;
    const controller = new AbortController();
    let timer: number | undefined;
    let first = true;
    const poll = async () => {
      // A poll started during a command cannot know the receipt sequence yet.
      if (commandPending.current) {
        timer = window.setTimeout(poll, 100);
        return;
      }
      const generation = commandGeneration.current;
      const superseded = () => {
        if (controller.signal.aborted) return true;
        if (generation === commandGeneration.current) return false;
        timer = window.setTimeout(poll, 100);
        return true;
      };
      try {
        const status =
          backend === 'compute' && directory
            ? ((await window.electron.compute.request(
                directory,
                `/jobs/${jobId}`
              )) as SimulationJob)
            : await simulationRequest<SimulationJob>(
                '/tools/get_job_status',
                { job_id: jobId },
                controller.signal
              );
        if (superseded()) return;
        if (status.job_id !== jobId || newerJob(observedJob.current, status) !== status) {
          timer = window.setTimeout(poll, 1200);
          return;
        }
        observedJob.current = status;
        setJobOffline(false);
        setJob(status);
        if (!commandPending.current) setCommand(null);
        if (status.status === 'completed') {
          const result =
            backend === 'compute' && directory
              ? ((await window.electron.compute.request(
                  directory,
                  `/jobs/${jobId}/results`
                )) as ResultManifest)
              : await simulationRequest<ResultManifest>(
                  '/tools/get_result_manifest',
                  { job_id: jobId, phase: selectedPhase },
                  controller.signal
                );
          if (superseded()) return;
          setResultsPending(false);
          setManifest(result);
          setManifestKey(`${jobId}:${selectedPhase}`);
          if (!first || saved?.jobId !== jobId) {
            setSelectedFrame(Math.max(0, (result.frames?.length ?? 1) - 1));
            // Completion updates data silently; only an explicit user/AI view request opens results.
          } else {
            setSelectedFrame((current) =>
              Math.min(current, Math.max(0, (result.frames?.length ?? 1) - 1))
            );
          }
          const next = resultCatalog(result, selectedPhase);
          setSelectedField((current) =>
            saved?.jobId === jobId && (saved.selectedPhase ?? 'all') === selectedPhase &&
            next.fields.some((field) => field.key === current)
              ? current
              : next.rigidOnly ? '' : pickDefaultResultField(next.fields.filter(next.isDefault))
          );
          return;
        }
        first = false;
        if (['failed', 'cancelled', 'interrupted', 'unknown'].includes(status.status)) return;
      } catch (error) {
        if (superseded()) return;
        if (error instanceof SolverRequestError && error.status === 409 &&
            (error.code === 'RESULTS_NOT_READY' || error.code === 'RESULT_NOT_READY')) {
          if (!controller.signal.aborted) {
            setResultsPending(true);
            timer = window.setTimeout(poll, 1200);
          }
          return;
        }
        if (!controller.signal.aborted) {
          setJobOffline(true);
          console.warn('无法读取当前作业', error);
        }
        if (error instanceof SolverRequestError && error.status === 410) return;
      }
      if (!controller.signal.aborted) timer = window.setTimeout(poll, 1200);
    };
    void poll();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [
    jobId,
    saved,
    selectedPhase,
    backend,
    directory,
    nativeWorkspaceEnabled,
    resultSourceCurrent,
    restoredResultSource?.integration,
  ]);

  useEffect(() => {
    // Protocol ownership is known before native Qt readiness. Public results
    // use their native catalog, not this historical binary particle transport.
    if (
      !jobId ||
      job?.status !== 'completed' ||
      nativeWorkspaceEnabled ||
      !legacyResultFramesEnabled ||
      manifestKey !== `${jobId}:${selectedPhase}`
    )
      return;
    const requestKey = frameRequestKey(jobId, selectedPhase, selectedFrame);
    const totalFrames = manifest?.frames?.length ?? 0;
    const scope = workspaceBudgetScopeRef.current;
    const activeFieldKey =
      resultAppearance === 'water' ? 'position' : (selectedField || 'position');
    const phaseFields = catalog.phaseFields(activeFieldKey);
    setLoadedFrameKey('');
    setRenderedResultKey('');
    let cancelled = false;
    const controller = new AbortController();
    sharedResultMemoryBudget.setActiveScope(scope);
    sharedResultMemoryBudget.cancelPrefetch(scope);
    const requestFrame = (frameIndex: number, isPrefetch = false): Promise<ParticleFrame> => {
      const priority = isPrefetch
        ? RESULT_CACHE_PRIORITY.PREFETCH
        : RESULT_CACHE_PRIORITY.CURRENT_FRAME;
      const budgetKey = buildResultFrameKey({
        scope,
        job_id: jobId,
        manifest_revision: manifest?.public_manifest?.revision,
        source_path: `${selectedPhase}:${frameIndex}`,
        phase_fields: phaseFields,
      });
      const cached = sharedResultMemoryBudget.get<ParticleFrame>(budgetKey, priority);
      if (cached) {
        if (!isPrefetch) {
          sharedResultMemoryBudget.demoteScope(scope, RESULT_CACHE_PRIORITY.HISTORY, budgetKey);
          sharedResultMemoryBudget.setPriority(budgetKey, RESULT_CACHE_PRIORITY.CURRENT_FRAME);
        }
        return Promise.resolve(cached);
      }
      return sharedResultMemoryBudget.runSingleFlight(
        budgetKey,
        { scope, priority, externalSignal: controller.signal },
        async (flightSignal) => {
          const next =
            backend === 'compute' && directory
              ? ((await window.electron.compute.request(
                  directory,
                  `/jobs/${jobId}/frames/${frameIndex}`,
                  {
                    phase: selectedPhase,
                    field: activeFieldKey,
                    phase_fields: phaseFields,
                    prefetch: isPrefetch,
                    signal: flightSignal,
                  }
                )) as ParticleFrame)
              : await simulationRequest<ParticleFrame>(
                  '/tools/get_particle_frame',
                  {
                    job_id: jobId,
                    frame_index: frameIndex,
                    phase: selectedPhase,
                    field: activeFieldKey,
                    phase_fields: phaseFields,
                    prefetch: isPrefetch,
                  },
                  flightSignal
                );
          flightSignal.throwIfAborted();
          const bytes = measureParticleFrameBytes(next);
          if (!isPrefetch) {
            sharedResultMemoryBudget.demoteScope(scope, RESULT_CACHE_PRIORITY.HISTORY, budgetKey);
          }
          sharedResultMemoryBudget.put(budgetKey, next, {
            scope,
            kind: 'frame',
            bytes,
            priority,
          });
          void scheduleFrameFieldValidityPrecompute(next, flightSignal);
          return next;
        }
      );
    };
    const timer = window.setTimeout(() => {
      void requestFrame(selectedFrame, false)
        .then((next) => {
          if (cancelled || controller.signal.aborted) return;
          if (next.frame_index === selectedFrame) {
            setFrame(next);
            setLoadedFrameKey(requestKey);
          }
          // Prefetch at most 1-2 adjacent frames on demand when budget headroom permits,
          // never issuing speculative fetches that exceed remaining memory budget alongside CURRENT_FRAME.
          prefetchScopeRef.current = `${jobId}:${selectedPhase}:${activeFieldKey}`;
          const currentBytes = Math.max(1, measureParticleFrameBytes(next));
          const maxPrefetchSlots = Math.max(
            0,
            Math.min(
              2,
              Math.floor(
                Math.max(0, sharedResultMemoryBudget.maxBytes - currentBytes) / currentBytes
              )
            )
          );
          const prefetch = [selectedFrame + 1, selectedFrame - 1]
            .filter(
              (neighbor) => neighbor >= 0 && neighbor < totalFrames && neighbor !== selectedFrame
            )
            .slice(0, maxPrefetchSlots);
          if (prefetch.length > 0) {
            void Promise.all(
              prefetch.map((neighbor) => requestFrame(neighbor, true).catch(() => undefined))
            );
          }
        })
        .catch((error) => {
          if (!cancelled && !controller.signal.aborted) console.warn('无法读取结果帧', error);
        });
    }, 80);
    return () => {
      window.clearTimeout(timer);
      cancelled = true;
      controller.abort();
      sharedResultMemoryBudget.cancelPrefetch(scope);
    };
  }, [
    jobId,
    job?.status,
    selectedFrame,
    selectedPhase,
    selectedField,
    catalog,
    manifestKey,
    resultAppearance,
    backend,
    directory,
    manifest,
    nativeWorkspaceEnabled,
    legacyResultFramesEnabled,
  ]);

  useEffect(() => {
    const scope = workspaceBudgetScopeRef.current;
    return () => {
      sharedResultMemoryBudget.clearScope(scope);
      clearPointCloudCache();
    };
  }, []);

  useEffect(() => {
    const scope = workspaceBudgetScopeRef.current;
    if (
      !resultGridVisible ||
      !jobId ||
      job?.status !== 'completed' ||
      backend !== 'mpm' ||
      nativeWorkspaceEnabled ||
      !legacyResultFramesEnabled
    ) {
      sharedResultMemoryBudget.clearKind('octree', scope);
      setResultOctreeGrid(null);
      return undefined;
    }
    const controller = new AbortController();
    void loadJobOctreeGrid(jobId, selectedFrame, controller.signal)
      .then((g) => {
        if (controller.signal.aborted) return;
        if (!g?.leaf_boxes_m || g.leaf_boxes_m.length < 6) {
          sharedResultMemoryBudget.clearKind('octree', scope);
          setResultOctreeGrid(null);
          return;
        }
        const grid: ComputationalGrid = {
          kind: g.grid_kind ?? g.kind ?? manifest?.computational_domain?.grid?.kind ?? 'octree',
          leaf_count: g.leaf_count ?? Math.floor(g.leaf_boxes_m.length / 6),
          cell_count: g.cell_count ?? g.leaf_count,
          max_level: g.max_level,
          topology_digest: g.topology_digest,
          axes_m: g.axes_m,
          leaf_boxes_m: g.leaf_boxes_m,
        };
        sharedResultMemoryBudget.clearKind('octree', scope);
        sharedResultMemoryBudget.put(
          buildResultFrameKey({
            scope,
            job_id: jobId,
            source_path: `octree:${selectedFrame}`,
          }),
          grid,
          {
            scope,
            kind: 'octree',
            bytes: measureOctreeGridBytes(grid),
            priority: RESULT_CACHE_PRIORITY.VISIBLE_PHASE,
          }
        );
        setResultOctreeGrid({
          jobId,
          frameIndex: selectedFrame,
          grid,
        });
      })
      .catch((error) => {
        if (!controller.signal.aborted) console.warn('无法读取八叉树网格', error);
      });
    return () => controller.abort();
  }, [
    backend,
    job?.status,
    jobId,
    legacyResultFramesEnabled,
    manifest?.computational_domain?.grid?.kind,
    nativeWorkspaceEnabled,
    resultGridVisible,
    selectedFrame,
  ]);

  const effectiveJobResultDomain = useMemo<ComputationalDomain | undefined>(() => {
    if (backend !== 'mpm') return undefined;
    const base = manifest?.computational_domain;
    if (!base) return undefined;
    if (
      !resultGridVisible ||
      !resultOctreeGrid ||
      resultOctreeGrid.jobId !== jobId ||
      resultOctreeGrid.frameIndex !== selectedFrame
    ) {
      return base;
    }
    return {
      ...base,
      grid: {
        ...base.grid,
        ...resultOctreeGrid.grid,
      },
    };
  }, [backend, jobId, manifest?.computational_domain, resultGridVisible, resultOctreeGrid, selectedFrame]);

  const resizeCleanup = useRef<(() => void) | undefined>(undefined);
  useEffect(() => () => resizeCleanup.current?.(), []);
  const handleResizePointerDown = (event: React.PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0 || resizeCleanup.current) return;
    event.preventDefault();
    const handle = event.currentTarget;
    const { pointerId, clientX } = event;
    handle.setPointerCapture?.(pointerId);
    document.body.classList.add('pc-resizing-workspace');
    setIsDragging(true);
    let next = effectiveWidth;
    let frame = 0;
    const move = (e: PointerEvent) => {
      if (e.pointerId !== pointerId) return;
      next = clampWidth(effectiveWidth + clientX - e.clientX, maxWorkspaceWidth);
      if (!frame) frame = requestAnimationFrame(() => {
        frame = 0;
        setWidth(next);
      });
    };
    const stop = (e?: PointerEvent | Event) => {
      if (e && 'pointerId' in e && e.pointerId !== pointerId) return;
      cancelAnimationFrame(frame);
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', stop);
      window.removeEventListener('pointercancel', stop);
      window.removeEventListener('blur', stop);
      handle.removeEventListener('lostpointercapture', stop);
      if (handle.hasPointerCapture?.(pointerId)) handle.releasePointerCapture(pointerId);
      document.body.classList.remove('pc-resizing-workspace');
      resizeCleanup.current = undefined;
      setIsDragging(false);
      setWidth(next);
      saveWorkspacePreference(WORKSPACE_WIDTH_STORAGE_KEY, String(next));
    };
    resizeCleanup.current = stop;
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', stop);
    window.addEventListener('pointercancel', stop);
    window.addEventListener('blur', stop);
    handle.addEventListener('lostpointercapture', stop);
  };

  const expanded = open && canOpen;
  const precisionCadVisible =
    cadRuntime?.available && (independentCad || precisionCadOpen) &&
    displayedTab === 'model' && Boolean(directory && sessionId);
  useEffect(() => {
    // An active panel reads its own requests. Wake a closed or legacy workspace
    // only on a live tool completion, never by replaying chat history.
    if (hidden || !directory || !sessionId || !cadRuntime?.available || (precisionCadVisible && open)) return;
    let current = true;
    const onComplete = async (event: Event) => {
      if ((event as CustomEvent<{ sessionId?: string }>).detail?.sessionId !== sessionId) return;
      const sequence = linkSequence.current;
      const reply = await window.electron.precisionCad.request(directory, sessionId, { action: 'workspace_state' })
        .catch(() => null);
      if (!current || sequence !== linkSequence.current || !reply?.ok || !('documents' in reply.result)) return;
      const target = takeCadViewRequest(sessionId, reply.result.view_request, reply.result.documents);
      if (target) showWorkspace('model', target);
    };
    window.addEventListener(AppEvents.SESSION_TOOL_COMPLETED, onComplete);
    return () => {
      current = false;
      window.removeEventListener(AppEvents.SESSION_TOOL_COMPLETED, onComplete);
    };
  }, [cadRuntime, directory, hidden, open, precisionCadVisible, sessionId, showWorkspace]);
  const currentSeries = imported?.directory === directory &&
    (!selection || (!seriesError && imported.selection === selection.revision &&
      imported.series.job_id === selection.jobId &&
      (!selection.manifestRevision || imported.series.manifest_revision === selection.manifestRevision))) &&
    (!resultJob || imported.series.job_id === resultJob) ? imported.series : null;
  const importedResultVisible = independentCad && displayedTab === 'result' && Boolean(currentSeries);
  const nativeModelTab =
    usesLegacyCad && !precisionCadVisible && nativeGeometryPresent &&
    (nativeWorkspaceEnabled || displayedTab === 'model');
  expandedRef.current = expanded;
  const modelGeometry = useMemo(
    () =>
      activeCase
        ? {
            ...activeCase.geometry,
            particle_cloud: initialCloud,
          }
        : undefined,
    [activeCase, initialCloud]
  );

  const tabContent = (() => {
    if (nativeModelTab || precisionCadVisible) return null;
    if (displayedTab === 'model' && independentCad && !cadRuntime.available) {
      return (
        <p role="status" className="px-4 py-6 text-text-secondary">
          {intl.formatMessage(i18n.precisionCadUnavailable)}
        </p>
      );
    }
    if (displayedTab === 'model' && modelingSignal?.active) {
      const modelingText = modelingSignal.hint || intl.formatMessage(i18n.switching);
      return (
        <div
          role="status"
          className="flex min-h-[260px] flex-col items-center justify-center gap-3 px-6 text-center text-xs text-text-secondary"
        >
          <p>
            <span
              className={
                hasRunningEllipsis(modelingText) ? 'pc-text-shimmer max-w-full' : undefined
              }
            >
              {modelingText}
            </span>
          </p>
        </div>
      );
    }
    if (displayedTab === 'model' && !activeCase && restoreError)
      return (
        <div
          className="flex min-h-[260px] flex-col items-center justify-center px-5 text-center"
          role="status"
        >
          <div className="flex max-w-[300px] flex-col items-center gap-3 rounded-2xl border border-border-primary bg-surface-raised/85 px-6 py-5 shadow-sm">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl border border-border-primary bg-background-secondary text-text-secondary">
              <AlertCircle className="h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
            </div>
            <p className="text-xs leading-relaxed text-text-secondary">
              {intl.formatMessage(
                restoreError === 'unbound' ? i18n.unboundHistory : i18n.restoreFailed
              )}
            </p>
            {restoreError === 'failed' && (
              <Button
                variant="outline"
                size="sm"
                onClick={() => {
                  setRestoreError(null);
                  setRestoreAttempt((current) => current + 1);
                }}
              >
                {intl.formatMessage(i18n.retry)}
              </Button>
            )}
          </div>
        </div>
      );
    if (displayedTab === 'model') {
      if (!activeCase) return <EmptyTab tab="model" />;
      return (
        <div
          style={{ visibility: workflow?.editing ? 'hidden' : 'visible' }}
          aria-busy={workflow?.editing}
        >
          <ParticlePreview
            key={activeCase.case_id}
            viewKey={`mpm-studio.case-view.v1.${activeCase.case_id}`}
            frame={null}
            geometry={modelGeometry}
            domain={
              backend === 'mpm'
                ? (domain ?? manifest?.computational_domain ?? modelGeometry?.computational_domain)
                : undefined
            }
            field="velocity_magnitude"
            showParticles={showParticles}
            mode={surfaceMode}
            onModeChange={setSurfaceMode}
            onParticlesChange={
              modelGeometry?.particle_cloud?.count || modelGeometry?.particle_points?.length
                ? setShowParticles
                : undefined
            }
            highlightedFaces={highlightedFaces}
            onReady={confirmDisplayed}
            onReference={
              backend === 'compute'
                ? undefined
                : async (faces) => {
                    if (!directory) return;
                    const region = await solverRequest<{ region_id: string; label: string }>(
                      'POST',
                      '/v1/regions',
                      {
                        geometry_id: activeCase.case_id,
                        definition: { type: 'face_set', face_ids: faces },
                        label: intl.formatMessage({
                          id: 'mpm.viewer.selectedSurface',
                          defaultMessage: 'Selected surface',
                        }),
                      }
                    );
                    await window.electron.workflow.reference(directory, {
                      geometryId: activeCase.case_id,
                      regionId: region.region_id,
                      label: region.label,
                    });
                  }
            }
          />
        </div>
      );
    }
    if (displayedTab === 'result') {
      if (!job) return <EmptyTab tab="result" />;
      return (
        <div className="space-y-3">
          {manifest && job.status === 'completed' ? (
            <>
              <div className="relative">
                <ParticlePreview
                  key={jobId}
                  viewKey={jobId ? `mpm-studio.job-view.v1.${jobId}` : undefined}
                  {...resultPreview}
                  geometry={frame?.geometry}
                  domain={effectiveJobResultDomain}
                  field={selectedField}
                  time={frame?.time}
                  timeUnit={frame?.time_unit ?? 's'}
                  onCanvasReady={handleResultCanvasReady}
                  exporting={exportingVideo}
                  onAppearanceChange={setResultAppearance}
                  onBackgroundChange={setResultBackground}
                  onGridVisibleChange={setResultGridVisible}
                  onReady={confirmResultDisplayed}
                />
                {resultAppearance === 'field' && selectedField && frame && (
                  <div
                    className="pointer-events-auto absolute z-[1]"
                    style={{
                      left: `${legendPosition.left}%`,
                      top: `${legendPosition.top}%`,
                      width: '65%',
                    }}
                  >
                    <FieldLegend
                      frame={frame}
                      field={selectedField}
                      label={
                        selectedField in i18n
                          ? intl.formatMessage(i18n[selectedField as keyof typeof i18n])
                          : (manifest.fields?.find((item) => item.key === selectedField)?.label ??
                            selectedField)
                      }
                      unit={manifest.fields?.find((item) => item.key === selectedField)?.unit}
                      background={resultBackground}
                      onPointerDown={handleLegendPointerDown}
                    />
                  </div>
                )}
              </div>
              <div
                className="grid min-w-0 grid-cols-1 items-start gap-2.5 rounded-2xl border border-border-primary/65 bg-surface-raised/85 p-3 shadow-sm backdrop-blur-md"
                data-testid="result-footer"
              >
                <div className="order-2 min-w-0">
                  <ResultPlayback
                    key={`${jobId}:${selectedPhase}`}
                    count={frameCount}
                    index={selectedFrame}
                    ready={frameIsCurrent}
                    frames={manifest?.frames}
                    timeUnit={frame?.time_unit}
                    onChange={setSelectedFrame}
                    onExport={exportResultVideo}
                    onCancelExport={() => exportCancelRef.current?.()}
                    exporting={exportingVideo}
                  />
                </div>
                <div
                  className="order-1 flex min-w-0 flex-wrap items-center gap-2"
                  data-testid="result-field-controls"
                >
                  {(manifest.phases?.length ?? 0) > 1 && (
                    <AppSelect
                      size="sm"
                      aria-label={intl.formatMessage(i18n.phase)}
                      value={selectedPhase}
                      onValueChange={(value) => setSelectedPhase(value)}
                      className="min-w-0 flex-1"
                      options={['all', ...(manifest.phases ?? [])].map((phase) => ({
                        value: phase,
                        label: intl.formatMessage(
                          phase === 'water' || phase === 'fluid'
                            ? i18n.water
                            : phase === 'rigid' || phase === 'rigid_surface'
                              ? { id: 'mpm.viewer.solidRigid', defaultMessage: 'Rigid' }
                              : phase === 'solid'
                                ? i18n.solid
                                : phase === 'particles'
                                  ? i18n.particleMaterial
                                  : i18n.all
                        ),
                      }))}
                    />
                  )}
                  {resultAppearance === 'field' && (
                    <div className="flex min-w-0 flex-[3] items-center gap-2">
                      <ResultFieldSelect
                        key={`${jobId}:${selectedPhase}`}
                        size="sm"
                        aria-label={intl.formatMessage(i18n.field)}
                        value={selectedFieldGroup?.id ?? selectedField}
                        onValueChange={(value) => {
                          if (catalog.rigidOnly && !value) return setSelectedField('');
                          const group = fieldGroups.find((item) => item.id === value);
                          if (group) setSelectedField(group.primary.key);
                        }}
                        className="min-w-0 flex-[2]"
                        options={[...fieldGroups.map((group) => ({
                          value: group.id,
                          showByDefault: catalog.isDefault(group.primary),
                          label: `${
                            group.primary.key in i18n
                              ? intl.formatMessage(i18n[group.primary.key as keyof typeof i18n])
                              : (group.primary.label ?? group.primary.key)
                          }${group.primary.unit ? `（${group.primary.unit}）` : ''}`,
                        })), ...(catalog.rigidOnly ? [{
                          value: '', label: intl.formatMessage({ id: 'precisionCad.resultVtuUniform', defaultMessage: 'Uniform color' }),
                        }] : [])]}
                      />
                      <AppSelect
                        size="sm"
                        aria-label={intl.formatMessage(i18n.direction)}
                        value={selectedDirection ?? ''}
                        disabled={!selectedFieldGroup?.vector}
                        onValueChange={(value) => {
                          if (selectedFieldGroup?.vector && value) {
                            const item =
                              selectedFieldGroup.components[
                                value as 'magnitude' | 'x' | 'y' | 'z'
                              ];
                            if (item) setSelectedField(item.key);
                          }
                        }}
                        className="min-w-0 flex-1"
                        options={
                          !selectedFieldGroup?.vector
                            ? [{ value: '', label: intl.formatMessage(i18n.directionNone) }]
                            : (['magnitude', 'x', 'y', 'z'] as const)
                                .filter((component) => Boolean(selectedFieldGroup.components[component]))
                                .map((component) => {
                                  const label =
                                    component === 'magnitude'
                                      ? i18n.magnitude
                                      : component === 'x'
                                        ? i18n.axisX
                                        : component === 'y'
                                          ? i18n.axisY
                                          : i18n.axisZ;
                                  return {
                                    value: component,
                                    label: intl.formatMessage(label),
                                  };
                                })
                        }
                      />
                    </div>
                  )}
                  {resultAppearance === 'water' ? (
                    <p className="py-1.5 text-xs text-text-secondary">
                      {intl.formatMessage(renderingMessages.waterHint)}
                    </p>
                  ) : null}
                </div>
              </div>
            </>
          ) : (() => {
            const isZh = intl.locale.toLowerCase().startsWith('zh');
            const status = String(job.status ?? '').toLowerCase();
            const isPausedJob = status === 'paused';
            const isPausingJob = status === 'pause_requested';
            const isEquilibratingJob = isEquilibrating({
              status,
              progress_phase: job.progress_phase,
              progress_diagnostics: job.progress_diagnostics,
            });
            const isActiveJob =
              status === 'cancel_requested' ||
              status === 'queued' ||
              status === 'preparing' ||
              status === 'starting' ||
              status === 'running' ||
              status === 'finalizing' ||
              isPausingJob;
            const isFailedJob =
              status === 'failed' || status === 'interrupted' || status === 'cancelled' || status === 'canceled';
            const pct = isEquilibratingJob
              ? (progressPercent({
                  status,
                  progress: job.progress,
                  progress_phase: job.progress_phase,
                  progress_diagnostics: job.progress_diagnostics,
                }) ?? null)
              : (isActiveJob || isPausedJob) &&
                  status !== 'finalizing' &&
                  typeof job.progress === 'number' &&
                  Number.isFinite(job.progress)
                ? Math.min(
                    99.9,
                    Math.max(
                      0,
                      job.progress > 1 ? job.progress : job.progress * 100
                    )
                  )
                : null;
            const eqStep = job.progress_diagnostics?.equilibrium_step;
            const stepText = isEquilibratingJob
              ? typeof eqStep === 'number' && Number.isFinite(eqStep)
                ? `${eqStep}`
                : typeof job.step === 'number' && Number.isFinite(job.step)
                  ? `${job.step}`
                  : null
              : typeof job.step === 'number' && Number.isFinite(job.step)
                ? typeof job.steps === 'number' && job.steps > 0
                  ? `${job.step} / ${job.steps}`
                  : `${job.step}`
                : null;
            const eqTime = isEquilibratingJob
              ? equilibriumTimeQuantity(job.progress_diagnostics)
              : null;
            const eqTotal = isEquilibratingJob
              ? equilibriumTotalTimeQuantity(job.progress_diagnostics)
              : null;
            const eqTimeText =
              eqTime && eqTotal
                ? `${quantity(eqTime)} / ${quantity(eqTotal)}`
                : eqTime
                  ? quantity(eqTime)
                  : null;
            const eqRmsRaw = isEquilibratingJob ? formatRmsSpeed(job.progress_diagnostics) : '—';
            const eqRmsText = eqRmsRaw !== '—' ? eqRmsRaw : null;
            const lifecycle = lifecycleText(job, isZh);
            const diagnostics = jobDiagnostics(job, isZh);
            const titleText = jobOffline && !isFailedJob
              ? (isZh ? '连接中断，作业状态待核实' : 'Offline. Job status unconfirmed')
              : resultsPending && status === 'completed'
              ? (isZh ? '结果清单尚未就绪' : 'Result manifest pending')
              : status === 'interrupted' || status === 'unknown'
              ? (isZh ? '作业状态待核实' : 'Job status unconfirmed')
              : status === 'cancel_requested'
                ? (isZh ? '正在取消' : 'Cancelling')
                : status === 'queued'
                  ? (isZh ? '等待计算' : 'Waiting to run')
                  : isPausedJob
              ? isZh
                ? '求解计算已暂停'
                : 'Simulation paused'
              : isPausingJob
                ? isZh
                  ? '正在当前时间步边界保存断点并暂停…'
                  : 'Saving step checkpoint and pausing…'
                : isActiveJob
                  ? status === 'finalizing'
                    ? isZh
                      ? '正在汇总并注册三维仿真结果…'
                      : 'Finalizing and registering 3D simulation results…'
                    : isEquilibratingJob
                      ? isZh
                        ? '初始地应力平衡中…'
                        : 'Initial geostatic equilibration…'
                      : isZh
                        ? '求解计算正在进行中…'
                        : 'Simulation is running…'
                  : isFailedJob
                    ? isZh
                      ? status === 'failed'
                        ? '本次求解任务未能完成'
                        : '本次求解任务已取消'
                      : status === 'failed'
                        ? 'Simulation job failed'
                        : 'Simulation job cancelled'
                    : isZh
                      ? '正在加载三维仿真结果场…'
                      : 'Loading 3D simulation results…';
            const detailText =
              (job.error?.message ? sanitizeClientErrorText(job.error.message) : '') ||
              (job.message?.trim() ? sanitizeClientErrorText(job.message.trim()) : '') ||
              (['cancel_requested', 'queued', 'interrupted', 'unknown', 'cancelled', 'canceled'].includes(status) ? '' : isPausedJob
                ? isZh
                  ? '点击「继续计算」可从断点恢复。'
                  : 'Click Resume to continue from the checkpoint.'
                : isActiveJob
                  ? ''
                  : isFailedJob
                    ? isZh
                      ? '请在左侧对话或诊断日志中查看具体原因，调整参数后重新运行。'
                      : 'Check the chat diagnostics for details and re-run after adjusting parameters.'
                    : '');
            const canControlMpm = backend !== 'compute' && Boolean(jobId) && command !== 'sending';
            const canPause =
              canControlMpm && (job.available_actions?.includes('pause') ?? true) &&
              (status === 'queued' ||
                status === 'preparing' ||
                status === 'starting' ||
                status === 'running');
            const canResume = canControlMpm && isPausedJob && (job.available_actions?.includes('resume') ?? true);
            const canCancel =
              canControlMpm && status !== 'cancel_requested' &&
              (job.available_actions?.includes('cancel') ??
                (canPause || isPausedJob || isPausingJob || status === 'finalizing'));
            const runJobCommand = async (
              route: '/tools/pause_job' | '/tools/resume_job' | '/tools/cancel_job',
              bypassCudaCheck = false
            ) => {
              if (!jobId || commandPending.current) return;
              const generation = ++commandGeneration.current;
              commandPending.current = true;
              if (route === '/tools/cancel_job') setCommand('sending');
              try {
                const checkEnv = window.electron?.compute?.checkEnvironment;
                if (
                  !bypassCudaCheck &&
                  route === '/tools/resume_job' &&
                  backend !== 'compute' &&
                  typeof checkEnv === 'function'
                ) {
                  const envReport = await checkEnv().catch(() => undefined);
                  if (generation !== commandGeneration.current) return;
                  if (isLocalCudaMissingReport(envReport)) {
                    setCudaDialogState({
                      open: true,
                      onReady: () => runJobCommand(route, true),
                    });
                    return;
                  }
                }
                const updated = await simulationRequest<SimulationJob>(route, { job_id: jobId });
                if (generation !== commandGeneration.current) return;
                if (updated.job_id !== jobId) throw new Error('作业回执不匹配。');
                if (newerJob(observedJob.current, updated) !== updated) return;
                observedJob.current = updated;
                setJobOffline(false);
                setJob(updated);
                setCommand(null);
              } catch (err) {
                if (generation === commandGeneration.current) {
                  if (route === '/tools/resume_job' && backend !== 'compute' && isLocalCudaMissingError(err)) {
                    setCudaDialogState({
                      open: true,
                      reason: err instanceof Error ? err.message : undefined,
                      onReady: () => runJobCommand(route, true),
                    });
                  } else {
                    setCommand('unconfirmed');
                  }
                }
              } finally {
                if (generation === commandGeneration.current) {
                  commandPending.current = false;
                  commandGeneration.current++;
                }
              }
            };
            return (
              <div
                role="status"
                data-testid="simulation-result-job-status"
                className="flex min-h-[280px] flex-col items-center justify-center px-5 text-center"
              >
                <div className="flex w-full max-w-[360px] flex-col items-center gap-3 rounded-2xl border border-border-primary bg-surface-raised/85 px-6 py-5 shadow-sm">
                  <div className="flex h-9 w-9 items-center justify-center rounded-xl border border-border-primary bg-background-secondary text-text-secondary">
                    {isFailedJob ? (
                      <AlertCircle className="h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
                    ) : (
                      <BarChart3
                        className={`h-4 w-4${isPausedJob ? '' : ' animate-pulse'}`}
                        strokeWidth={1.75}
                        aria-hidden="true"
                      />
                    )}
                  </div>
                  <p className="text-xs font-medium text-text-primary">
                    <span className={!isFailedJob && !isPausedJob ? 'pc-text-shimmer' : undefined}>
                      {titleText}
                    </span>
                  </p>
                  {command && !isFailedJob && <p className="text-xs">
                    {command === 'sending'
                      ? (isZh ? '正在发送取消请求…' : 'Sending cancellation…')
                      : (isZh ? '请求未确认，正在核实作业状态。' : 'Request unconfirmed. Checking job status.')}
                  </p>}
                  {lifecycle && <p className="break-words text-xs">{lifecycle}</p>}
                  {diagnostics && <p className="break-words text-xs">{diagnostics}</p>}
                  {job.diagnostic_artifacts?.map(item => (
                    <p className="break-all text-xs" key={item.artifact_id}>
                      {isZh ? '诊断文件' : 'Diagnostic artifact'} · {item.artifact_id}
                    </p>
                  ))}
                  {(pct !== null || stepText || isEquilibratingJob) && (
                    <div className="w-full space-y-1.5">
                      <div className="flex items-center justify-between text-xs tabular-nums text-text-secondary">
                        <span>
                          {stepText
                            ? isEquilibratingJob
                              ? isZh
                                ? `平衡步数 ${stepText}`
                                : `Equil. step ${stepText}`
                              : isZh
                                ? `步数 ${stepText}`
                                : `Step ${stepText}`
                            : eqTimeText ?? ''}
                        </span>
                        {pct !== null ? (
                          <span>{progressLabel(pct)}</span>
                        ) : isEquilibratingJob ? (
                          <span>{isZh ? '平衡收敛中' : 'Equilibrating'}</span>
                        ) : null}
                      </div>
                      {pct !== null ? (
                        <div className="h-1.5 w-full overflow-hidden rounded-[2px] bg-background-secondary">
                          <div
                            className="h-full rounded-[2px] bg-accent transition-all duration-300"
                            style={{ width: `${Math.max(2, pct)}%` }}
                          />
                        </div>
                      ) : isEquilibratingJob ? (
                        <div className="h-1.5 w-full overflow-hidden rounded-[2px] bg-background-secondary">
                          <div className="h-full w-1/3 rounded-[2px] bg-accent opacity-75" />
                        </div>
                      ) : null}
                      {isEquilibratingJob && (eqTimeText || eqRmsText) && (
                        <div className="flex items-center justify-between text-xs tabular-nums text-text-secondary">
                          <span>{stepText && eqTimeText ? eqTimeText : ''}</span>
                          {eqRmsText && (
                            <span>
                              {isZh ? `RMS 速度 ${eqRmsText}` : `RMS ${eqRmsText}`}
                            </span>
                          )}
                        </div>
                      )}
                    </div>
                  )}
                  {detailText && (
                    <p className="text-xs leading-relaxed text-text-secondary">{detailText}</p>
                  )}
                  {isFailedJob &&
                    backend !== 'compute' &&
                    (isLocalCudaMissingError(diagnostics) ||
                      isLocalCudaMissingError(detailText) ||
                      isLocalCudaMissingError(job.error)) && (
                      <div className="flex flex-wrap items-center justify-center gap-2 pt-1">
                        <Button
                          type="button"
                          size="sm"
                          data-testid="simulation-open-cuda-setup"
                          className="rounded-[2px]"
                          onClick={() =>
                            setCudaDialogState({
                              open: true,
                              reason: diagnostics || detailText || undefined,
                            })
                          }
                        >
                          {isZh ? '下载本地 CUDA 12 运行时' : 'Download CUDA 12 runtime'}
                        </Button>
                      </div>
                    )}
                  {(isActiveJob || isPausedJob) && (
                    <div className="flex flex-wrap items-center justify-center gap-2 pt-1">
                      {canPause && (
                        <Button
                          type="button"
                          variant="secondary"
                          size="sm"
                          data-testid="simulation-pause-job"
                          onClick={() => void runJobCommand('/tools/pause_job')}
                        >
                          {isZh ? '暂停计算' : 'Pause'}
                        </Button>
                      )}
                      {canResume && (
                        <Button
                          type="button"
                          variant="default"
                          size="sm"
                          data-testid="simulation-resume-job"
                          onClick={() => void runJobCommand('/tools/resume_job')}
                        >
                          {isZh ? '继续计算' : 'Resume'}
                        </Button>
                      )}
                      {canCancel && (
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          data-testid="simulation-cancel-job"
                          onClick={() => void runJobCommand('/tools/cancel_job')}
                        >
                          {isZh ? '取消' : 'Cancel'}
                        </Button>
                      )}
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        onClick={() => void chooseTab('model')}
                      >
                        {isZh ? '查看前处理模型' : 'View Pre-processing Model'}
                      </Button>
                    </div>
                  )}
                </div>
              </div>
            );
          })()}
        </div>
      );
    }
    return <EmptyTab tab={tab} />;
  })();

  return (
    <motion.aside
      ref={asideRef}
      data-session-id={sessionId}
      data-vision-view={displayedTab}
      data-workspace-mode={
        showNativeTab
          ? (workspace?.mode ?? 'pre')
          : displayedTab === 'model'
            ? 'pre'
            : 'post'
      }
      data-workspace-pending={String(modePending)}
      data-native-geometry={
        nativeModelTab
          ? (nativeGeometry?.engine?.provider ?? nativeGeometry?.document?.provider ?? '')
          : ''
      }
      data-native-geometry-revision={
        nativeModelTab ? (nativeGeometry?.document?.revision ?? '') : ''
      }
      data-vision-ready={
        precisionCadVisible
          ? String(Boolean(expanded && !hidden && renderedCad))
          : nativeModelTab
          ? String(
              Boolean(
                expanded &&
                !hidden &&
                nativeViewReady &&
                nativeGeometry?.document &&
                nativeGeometry.engine?.status === 'ready' &&
                nativeGeometry.engine.native_window &&
                !modePending &&
                (displayedTab !== 'result' || (workspace?.available && !workspace.error))
              )
            )
          : displayedTab === 'model'
            ? String(
                Boolean(
                  activeCase &&
                  !restoreError &&
                  !workflow?.editing &&
                  workflow?.display &&
                  workflow.displayedRevision === workflow.display.revision &&
                  renderedModelKey === modelViewKey
                )
              )
            : importedResultVisible || selection ? 'false' : String(
                Boolean(
                  currentFrame &&
                  manifest &&
                  manifestKey === `${jobId}:${selectedPhase}` &&
                  job?.status === 'completed' &&
                  !workflow?.editing &&
                  renderedResultKey === resultViewKey &&
                  (resultAppearance === 'water' || hasResultField(currentFrame, selectedField))
                )
              )
      }
      data-geometry-id={(precisionCadVisible ? renderedCad?.documentId : activeCase?.case_id) ?? ''}
      data-precision-cad-revision={precisionCadVisible ? (renderedCad?.revision ?? '') : ''}
      data-job-id={importedResultVisible ? '' : nativeModelTab ? (workspace?.job_id ?? '') : (jobId ?? '')}
      data-field={
        importedResultVisible ? '' : nativeModelTab ? (workspace?.field ?? '') : displayedTab === 'result' ? selectedField : ''
      }
      data-phase={nativeModelTab || importedResultVisible ? '' : displayedTab === 'result' ? selectedPhase : ''}
      data-frame={
        importedResultVisible ? '' : nativeModelTab
          ? (workspace?.sample_index ?? '')
          : displayedTab === 'result' && currentFrame
            ? String(currentFrame.frame_index)
            : ''
      }
      className={`simulation-reading-panel no-drag relative flex h-full shrink-0 ${expanded ? 'ml-2 pc-inset-sheet rounded-[18px] overflow-visible' : 'bg-transparent'} ${isDragging ? 'select-none' : ''}`}
      style={{
        // Keep the aside directly in the chat flex row. A display:contents wrapper
        // has zero clientWidth and breaks the available-space measurement.
        display: hidden ? 'none' : undefined,
        width: expanded ? effectiveWidth : COLLAPSED_WORKSPACE_WIDTH,
        minWidth: 0,
      }}
      aria-label={intl.formatMessage(i18n.workspace)}
    >
      {expanded && (
        <div
          className="pc-workspace-resize absolute -left-[11px] inset-y-0 z-[110] flex w-[12px] touch-none cursor-col-resize justify-center"
          onPointerDown={handleResizePointerDown}
          data-dragging={isDragging}
          tabIndex={0}
          onKeyDown={(event) => {
            if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
            event.preventDefault();
            const next = clampWidth(effectiveWidth + (event.key === 'ArrowLeft' ? 16 : -16), maxWorkspaceWidth);
            setWidth(next);
            saveWorkspacePreference(WORKSPACE_WIDTH_STORAGE_KEY, String(next));
          }}
          role="separator"
          aria-label={intl.formatMessage(i18n.resize)}
          aria-orientation="vertical"
          aria-valuemin={MIN_WORKSPACE_WIDTH}
          aria-valuemax={maxWorkspaceWidth}
          aria-valuenow={effectiveWidth}
        >
          <span
            aria-hidden="true"
            className="w-0.5 rounded-full bg-accent opacity-0 transition-opacity"
          />
        </div>
      )}
      <HintTooltip content={intl.formatMessage(expanded ? i18n.collapse : i18n.expand)} side="bottom">
        <Button
          type="button"
          variant="ghost"
          size="xs"
          onClick={() => {
            markCadInteraction(sessionId);
            setCadView(null);
            setOpen((current) => !current);
          }}
          className={`no-drag absolute top-[10px] z-[100] rounded-lg ${expanded ? 'right-3' : 'right-4'}`}
          aria-label={intl.formatMessage(expanded ? i18n.collapse : i18n.expand)}
          aria-expanded={expanded}
        >
          <PanelLeft className="h-4 w-4 rotate-180" strokeWidth={1.75} />
        </Button>
      </HintTooltip>
      {expanded && (
        <div
          className={`flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden rounded-[inherit] bg-transparent ${nativeModelTab ? 'px-1' : 'px-3'}`}
        >
          <div className="no-drag relative z-[60] flex h-11 shrink-0 items-center gap-2 border-b border-border-primary/45 pr-10 text-sm">
            <div
              className="inline-flex shrink-0 items-center rounded-full bg-background-secondary/85 p-0.5 backdrop-blur-md"
              role="tablist"
              aria-label={intl.formatMessage(i18n.tabs)}
            >
              {tabs.map(({ value }) => (
                <button
                  key={value}
                  type="button"
                  role="tab"
                  aria-selected={displayedTab === value}
                  onClick={() => void chooseTab(value)}
                  disabled={modePending && modeRequest?.mode === (value === 'model' ? 'pre' : 'post')}
                  aria-busy={modePending}
                  className={`no-drag relative h-7 min-w-20 shrink-0 rounded-full px-3.5 text-sm transition-all ${displayedTab === value ? 'bg-surface-raised font-medium text-text-primary shadow-sm' : 'text-text-secondary hover:text-text-primary'}`}
                >
                  {intl.formatMessage(value === 'model' ? i18n.pre : i18n.post)}
                </button>
              ))}
            </div>
            <span
              className={`ml-1 min-w-0 truncate text-xs ${modeError || workspace?.error ? 'text-text-danger' : 'text-text-tertiary'}`}
              role="status"
              aria-live="polite"
            >
              {modeError || workspace?.error ? (
                intl.formatMessage(i18n.switchFailed)
              ) : modePending ? (
                <span className="pc-text-shimmer">{intl.formatMessage(i18n.switching)}</span>
              ) : nativeWorkspaceEnabled &&
                displayedTab === 'result' &&
                resultIsOutdated(nativeGeometry, workspace?.job_id) ? (
                intl.formatMessage(i18n.outdated)
              ) : nativeGeometryPresent && !nativeWorkspaceEnabled && displayedTab === 'result' ? (
                intl.formatMessage(i18n.legacy)
              ) : (
                ''
              )}
            </span>
            {directory && <ProjectResources directory={directory} state={nativeGeometry} showIndicator={false} />}
            {usesLegacyCad && cadRuntime?.available && directory && sessionId && displayedTab === 'model' && (
              <Button
                type="button"
                size="xs"
                variant={precisionCadVisible ? 'secondary' : 'ghost'}
                aria-pressed={precisionCadVisible}
                onClick={() => {
                  markCadInteraction(sessionId);
                  linkSequence.current++;
                  setCadView(null);
                  setPendingLink(null);
                  setPrecisionCadOpen((current) => !current);
                }}
              >
                {intl.formatMessage(i18n.precisionCad)}
              </Button>
            )}
          </div>
          {expanded && !hidden && (displayedTab === 'model' || jobId) && <GpuPressureNotice />}
          {resultNotices.length > 0 && (
            <div
              role="note"
              data-testid="native-result-notices"
              className="mx-2 mt-2 shrink-0 whitespace-pre-wrap break-words rounded-lg border border-border-primary bg-background-secondary/75 px-3 py-2 text-xs leading-relaxed text-text-secondary"
            >
              {resultNotices.join('\n')}
            </div>
          )}
          <div
            className={`min-h-0 flex-1 text-xs text-text-primary ${nativeModelTab || precisionCadVisible || importedResultVisible ? 'flex flex-col overflow-hidden' : 'overflow-auto py-4'}`}
            role="tabpanel"
          >
            {usesLegacyCad && directory && nativeGeometryPresent && nativeGeometry && (
              <div className={nativeModelTab ? 'flex min-h-0 flex-1 flex-col' : 'hidden'}>
                <NativeGeometryPanel
                  directory={directory}
                  sessionId={sessionId}
                  state={nativeGeometry}
                  visible={expanded && !hidden && nativeModelTab}
                  onReady={setNativeViewReady}
                />
              </div>
            )}
            {directory && precisionCadVisible && !hidden && (
              <PrecisionCadPanel
                key={directory}
                directory={directory}
                sessionId={sessionId}
                onRendered={setRenderedCad}
                modelingActive={Boolean(modelingSignal?.active)}
                modelingHint={modelingSignal?.hint ?? ''}
                cadViewRequest={cadView}
                onCadViewHandled={() => setCadView((pending) => pending === cadView ? null : pending)}
                discreteViewRequest={independentCad ? discreteView : null}
                viewActive={open}
                onDiscreteViewHandled={() => setPendingLink((link) => link?.request === discreteView ? null : link)}
              />
            )}
            {seriesJob && !currentSeries && !seriesError && displayedTab === 'result' && (
              <p role="status" className="p-2 text-xs text-text-secondary">
                {intl.locale.startsWith('zh') ? '正在读取已登记的结果索引…' : 'Loading registered result index…'}
              </p>
            )}
            {seriesError && independentCad && displayedTab === 'result' && (
              <p role="alert" className="p-2 text-xs text-text-danger">
                {intl.locale.startsWith('zh') ? '目标版本的结果索引不可用。' : 'Requested result index unavailable.'}
              </p>
            )}
            {independentCad &&
            displayedTab === 'result' &&
            directory &&
            sessionId &&
            !hidden && (currentSeries || (!seriesJob && !job && !jobId)) ? (
              <IndependentResultPreview
                key={JSON.stringify([directory, sessionId, currentSeries?.job_id, currentSeries?.manifest_revision, imported?.selection])}
                directory={directory}
                sessionId={sessionId}
                series={currentSeries}
                nativeFields={currentSeries ? imported?.nativeFields : undefined}
                onSeries={(series) => {
                  seriesRequest.current++;
                  setSeriesError(false);
                  setImported(series ? { directory, series, selection: selection?.revision } : null);
                }}
              >
                {tabContent}
              </IndependentResultPreview>
            ) : !nativeModelTab && !(seriesJob && displayedTab === 'result') && tabContent}
          </div>
        </div>
      )}
      <CudaRequiredDialog
        open={cudaDialogState.open}
        onOpenChange={(open) => setCudaDialogState((prev) => ({ ...prev, open }))}
        reason={cudaDialogState.reason}
        onReady={cudaDialogState.onReady}
        onConfigureRemote={() => navigate('/settings?section=compute')}
      />
    </motion.aside>
  );
}

export default SimulationWorkspace;
