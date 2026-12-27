import { ResultFieldSelect } from './ResultFieldSelect';
import { rigidPreview } from './resultField';
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import {
  BarChart3,
  Eye,
  EyeOff,
  SlidersHorizontal,
} from 'lucide-react';
import { defineMessages, useIntl } from '../../i18n';
import { isDefaultField, type NativeFields } from '../../geometry/nativeFields';
import type { CadPhaseResult, CadResultFrame, FrameFields, ImportedResultSeriesPayload } from '../../geometry/precisionCad';
import { decodeScalarColumn, hydrateBinaryViews } from '../../geometry/frameViews';
import { hasDomainGrid } from './computationalDomain';
import {
  RESULT_CACHE_PRIORITY,
  buildResultFrameKey,
  measureOctreeGridBytes,
  sharedResultMemoryBudget,
} from './resultMemoryBudget';
import { AppSelect } from '../ui/AppSelect';
import { HintTooltip } from '../ui/Tooltip';
import {
  DualPhaseLegendGroup,
  FieldLegend,
  PhaseGlyph,
  ScaleSettingsPopover,
  type LegendLayout,
  type MixedSolidPopoverControls,
  type PhaseScaleConfig,
  type SolidSubTarget,
} from './FieldLegend';
import { ScheduledVideoStream } from './scheduledVideoEncoder';
import { createGifStreamEncoder } from './gifEncoder';
import { cloudFromPoints } from './ParticleCloudLayer';
import { ParticlePreview } from './ParticlePreview';
import { FrameReader } from './frameReader';
import type { PointCloud } from './pointCloud';
import {
  ResultPlayback,
  type VideoExportFormat,
  type VideoExportOptions,
  type VideoExportProgress,
  type VideoExportResolution,
} from './ResultPlayback';
import { buildSequenceGifSchedule } from './resultTiming';
import type { PhaseName, PhaseRenderOptions, RenderPhaseKey, SimulationScene } from './SimulationScene';
import type {
  ComputationalDomain,
  ComputationalGrid,
  ParticleFrame,
  PhaseParticleData,
  ResultField,
} from './simulationClient';
import {
  FIELD_COLORS,
  fieldRange,
  formatScaleNumber,
  getPalette,
} from './viewerColors';
import { viewportPalette } from './viewportTheme';
import { themeDefaultDisplay, type ParticleAppearance } from './viewSettings';
import { renderCanvasNow } from './renderCapabilities';
import {
  exportCanvasToFormatBlob,
  getScreenshotFormatMeta,
  type ViewportCapturePreferences,
} from '../../utils/screenshotSettings';
import type { SvgLegendSpec } from '../Viewport/viewportSvgExporter';
import {
  buildResultModelKey,
  createDefaultPhaseControls,
  createDefaultPostProcessState,
  createDefaultRigidControl,
  postViewStorageKey,
  readPostProcessState,
  writePostProcessState,
  type PhaseControlState,
} from './postProcessStorage';

const messages = defineMessages({
  field: { id: 'precisionCad.resultVtuField', defaultMessage: 'Point field' },
  uniform: { id: 'precisionCad.resultVtuUniform', defaultMessage: 'Uniform color' },
  solidPhase: { id: 'mpm.viewer.phaseSolid', defaultMessage: 'Solid' },
  waterPhase: { id: 'mpm.viewer.phaseWater', defaultMessage: 'Fluid' },
  solidDeformable: { id: 'mpm.viewer.solidDeformable', defaultMessage: 'Deformable' },
  solidRigid: { id: 'mpm.viewer.solidRigid', defaultMessage: 'Rigid' },
  displacement: { id: 'mpm.viewer.displacement_magnitude', defaultMessage: 'Displacement' },
  velocity: { id: 'mpm.viewer.velocity_magnitude', defaultMessage: 'Velocity' },
  stress: { id: 'mpm.viewer.stressGroup', defaultMessage: 'Stress' },
  pressure: { id: 'mpm.viewer.pressure', defaultMessage: 'Pressure' },
  mass: { id: 'mpm.viewer.mass', defaultMessage: 'Mass' },
  volume: { id: 'mpm.viewer.volume', defaultMessage: 'Volume' },
  compMagnitude: { id: 'mpm.viewer.magnitude', defaultMessage: 'Magnitude' },
  compX: { id: 'mpm.viewer.axisX', defaultMessage: 'X' },
  compY: { id: 'mpm.viewer.axisY', defaultMessage: 'Y' },
  compZ: { id: 'mpm.viewer.axisZ', defaultMessage: 'Z' },
  compVonMises: { id: 'mpm.viewer.stressVonMises', defaultMessage: 'Von Mises' },
  toggleVisibility: { id: 'mpm.viewer.togglePhaseVisibility', defaultMessage: 'Toggle phase visibility' },
  phaseFieldSelect: { id: 'mpm.viewer.phaseFieldSelect', defaultMessage: 'Select phase field' },
  phaseComponentSelect: { id: 'mpm.viewer.phaseComponentSelect', defaultMessage: 'Select field component' },
  scaleSettings: { id: 'mpm.viewer.scaleSettings', defaultMessage: 'Scale settings' },
  scaleShort: { id: 'mpm.viewer.scaleShort', defaultMessage: 'Scale' },
  screenshot: { id: 'mpm.viewer.saveScreenshot', defaultMessage: 'Save image' },
  allPhasesHidden: {
    id: 'mpm.viewer.allPhasesHidden',
    defaultMessage: 'All material phases are currently hidden.',
  },
  showAllPhases: { id: 'mpm.viewer.showAllPhases', defaultMessage: 'Show all' },
  emptyTitle: { id: 'mpm.viewer.postEmptyTitle', defaultMessage: 'Post-processing results' },
  emptyDesc: {
    id: 'mpm.viewer.postEmptyDesc',
    defaultMessage:
      'Simulation results for this conversation load here automatically for field inspection, phase filtering, playback, and export.',
  },
});

export type ImportedResultSeries = ImportedResultSeriesPayload;

type ImportedFrame = ParticleFrame & Pick<CadResultFrame, 'job_id' | 'manifest_revision' | 'source_path'> & {
  fields: ResultField[];
};

type PhaseFieldOption = {
  id: string;
  label: string;
  primary: ResultField;
  components: Array<{ suffix: string; field: ResultField }>;
};

function normalizeOriginOffsetM(
  raw: readonly number[] | undefined | null
): [number, number, number] | undefined {
  if (
    Array.isArray(raw) &&
    raw.length >= 3 &&
    Number.isFinite(raw[0]) &&
    Number.isFinite(raw[1]) &&
    Number.isFinite(raw[2])
  ) {
    return [Number(raw[0]), Number(raw[1]), Number(raw[2])];
  }
  return undefined;
}

function shiftWorldBoundsToLocal(
  box: number[][] | undefined,
  offset?: readonly [number, number, number]
): number[][] | undefined {
  if (!box || box.length !== 2 || box[0]!.length < 3 || box[1]!.length < 3 || !offset) {
    return box;
  }
  if (offset[0] === 0 && offset[1] === 0 && offset[2] === 0) return box;
  return [
    [box[0]![0]! - offset[0], box[0]![1]! - offset[1], box[0]![2]! - offset[2]],
    [box[1]![0]! - offset[0], box[1]![1]! - offset[1], box[1]![2]! - offset[2]],
  ];
}

function phaseResultToCloud(
  phaseData: CadPhaseResult,
  fallbackBounds?: number[][],
  originOffsetM?: [number, number, number]
): PointCloud {
  const count = Math.floor((phaseData.positions?.length ?? 0) / 3);
  const positions =
    phaseData.positions instanceof Float32Array
      ? phaseData.positions
      : Float32Array.from(phaseData.positions ?? []);
  const ids =
    phaseData.particle_ids instanceof Uint32Array
      ? phaseData.particle_ids
      : Uint32Array.from(phaseData.particle_ids ?? []);
  const triangles =
    phaseData.triangles && phaseData.triangles.length > 0
      ? phaseData.triangles instanceof Uint32Array
        ? phaseData.triangles
        : Uint32Array.from(phaseData.triangles)
      : undefined;
  const fields: Record<string, Float32Array> = Object.create(null);
  for (const [key, values] of Object.entries(phaseData.scalars ?? {})) {
    if (phaseData.phase === 'rigid' && !isDefaultField('rigid', key)) continue;
    fields[key] = decodeScalarColumn(values);
  }
  const rawBounds =
    Array.isArray(phaseData.bounding_box) && phaseData.bounding_box.length === 2
      ? phaseData.bounding_box
      : Array.isArray(fallbackBounds) && fallbackBounds.length === 2
        ? fallbackBounds
        : [
            [0, 0, 0],
            [0, 0, 0],
          ];
  const bounds = shiftWorldBoundsToLocal(rawBounds, originOffsetM) ?? rawBounds;
  return {
    ...(originOffsetM ? { originOffsetM } : {}),
    positions,
    ids,
    ...(triangles ? { triangles } : {}),
    ...(phaseData.representation ? { representation: phaseData.representation } : {}),
    ...(typeof phaseData.body_count === 'number' ? { bodyCount: phaseData.body_count } : {}),
    fields,
    ranges: phaseData.ranges ?? {},
    bounds,
    count,
    totalCount: phaseData.total_points ?? count,
    sampled: false,
    fieldRangeScope: 'full',
  };
}

function decodeImportedFrame(source: CadResultFrame): ImportedFrame {
  const compDomain = source.computational_domain as ComputationalDomain | undefined;
  const frameOriginOffsetM =
    normalizeOriginOffsetM(source.origin_offset_m) ??
    normalizeOriginOffsetM(compDomain?.grid?.origin_offset_m);
  const sourcePhases = source.phases;
  if (sourcePhases && (sourcePhases.solid || sourcePhases.rigid || sourcePhases.water)) {
    const phases: Partial<Record<RenderPhaseKey, PhaseParticleData>> = {};
    let resolvedFrameOrigin = frameOriginOffsetM;
    for (const phaseKey of ['solid', 'rigid', 'water'] as const) {
      const p = sourcePhases[phaseKey];
      if (!p) continue;
      const phaseOrigin = normalizeOriginOffsetM(p.origin_offset_m) ?? frameOriginOffsetM;
      resolvedFrameOrigin ??= phaseOrigin;
      phases[phaseKey] = {
        ...(phaseOrigin ? { origin_offset_m: phaseOrigin } : {}),
        phase: phaseKey,
        label: p.label,
        ...(p.representation ? { representation: p.representation } : {}),
        ...(typeof p.body_count === 'number' ? { bodyCount: p.body_count } : {}),
        cloud: phaseResultToCloud(p, source.bounding_box, phaseOrigin),
        totalCount: p.total_points,
        fields: phaseKey === 'rigid' ? p.fields.filter(({ key }) => isDefaultField('rigid', key)) : p.fields,
        ranges: p.ranges,
        bounding_box: p.bounding_box,
      };
    }
    const emptyCloud = cloudFromPoints([], source.bounding_box, resolvedFrameOrigin);
    return {
      ...(resolvedFrameOrigin ? { origin_offset_m: resolvedFrameOrigin } : {}),
      job_id: source.job_id,
      manifest_revision: source.manifest_revision,
      source_path: source.source_path,
      points: [],
      cloud: {
        ...emptyCloud,
        ...(resolvedFrameOrigin ? { originOffsetM: resolvedFrameOrigin } : {}),
        ranges: source.ranges ?? {},
        totalCount: source.total_points,
        fieldRangeScope: 'full',
      },
      phases,
      fields: source.fields ?? [],
      ranges: source.ranges ?? {},
      total_points: source.total_points,
      bounding_box: source.bounding_box,
      computational_domain: compDomain,
      step: source.step,
      time: source.time,
      time_unit: source.time_unit ?? 's',
    };
  }

  const { phases: _ignoredPhases, ...legacySource } = source;
  const cloud = cloudFromPoints(
    legacySource.points,
    legacySource.bounding_box,
    frameOriginOffsetM
  );
  return {
    ...legacySource,
    ...(frameOriginOffsetM ? { origin_offset_m: frameOriginOffsetM } : {}),
    points: legacySource.points as ParticleFrame['points'],
    computational_domain: compDomain,
    cloud: {
      ...cloud,
      ...(frameOriginOffsetM ? { originOffsetM: frameOriginOffsetM } : {}),
      fields: Object.fromEntries(
        legacySource.fields.map(({ key }) => [
          key,
          Float32Array.from(legacySource.points, (point) => {
            const raw = point[key];
            return raw === null || raw === undefined ? Number.NaN : Number(raw);
          }),
        ])
      ),
      ranges: legacySource.ranges,
      totalCount: legacySource.total_points,
      fieldRangeScope: 'full',
    },
  };
}

function buildPhaseFieldGroups(
  fields: ResultField[],
  intl: ReturnType<typeof useIntl>
): PhaseFieldOption[] {
  const groups = new Map<string, PhaseFieldOption>();
  for (const field of fields) {
    const vecMatch = /^(displacement|velocity)_(magnitude|x|y|z)$/.exec(field.key);
    if (vecMatch) {
      const [, family, suffix] = vecMatch;
      const existing = groups.get(family);
      const label = intl.formatMessage(
        family === 'displacement' ? messages.displacement : messages.velocity
      );
      if (!existing) {
        groups.set(family, {
          id: family,
          label,
          primary: field,
          components: [{ suffix, field }],
        });
      } else {
        existing.components.push({ suffix, field });
        if (suffix === 'magnitude') existing.primary = field;
      }
      continue;
    }

    const stressMatch = /^stress_(von_mises|xx|yy|zz|xy|xz|yz)$/.exec(field.key);
    if (stressMatch) {
      const [, suffix] = stressMatch;
      const existing = groups.get('stress');
      const label = intl.formatMessage(messages.stress);
      if (!existing) {
        groups.set('stress', {
          id: 'stress',
          label,
          primary: field,
          components: [{ suffix, field }],
        });
      } else {
        existing.components.push({ suffix, field });
        if (suffix === 'von_mises') existing.primary = field;
      }
      continue;
    }

    const scalarLabel =
      field.key === 'pressure'
        ? intl.formatMessage(messages.pressure)
        : field.key === 'mass'
          ? intl.formatMessage(messages.mass)
          : field.key === 'volume'
            ? intl.formatMessage(messages.volume)
            : (field.label ?? field.key);
    groups.set(field.key, {
      id: field.key,
      label: scalarLabel,
      primary: field,
      components: [],
    });
  }
  return [...groups.values()];
}

function componentDisplayLabel(suffix: string, intl: ReturnType<typeof useIntl>): string {
  switch (suffix) {
    case 'magnitude':
      return intl.formatMessage(messages.compMagnitude);
    case 'x':
      return intl.formatMessage(messages.compX);
    case 'y':
      return intl.formatMessage(messages.compY);
    case 'z':
      return intl.formatMessage(messages.compZ);
    case 'von_mises':
      return intl.formatMessage(messages.compVonMises);
    case 'xx':
    case 'yy':
    case 'zz':
      return `σ${suffix}`;
    case 'xy':
    case 'xz':
    case 'yz':
      return `τ${suffix}`;
    default:
      return suffix;
  }
}

function resolvePreferredPhaseField(
  data: PhaseParticleData,
  phase: RenderPhaseKey,
  requested: string
) {
  const resident = data.fields.filter(({ key }) => data.cloud.fields?.[key]);
  return resident.find(({ key }) => key === requested) ??
    resident.find(({ key }) => isDefaultField(phase, key));
}

export function buildPhaseFieldsRequest(params: {
  seriesKind?: 'vtu' | 'unified-dual-phase';
  phaseControls: Record<PhaseName, Pick<PhaseControlState, 'visible' | 'fieldKey' | 'uniformColor'>>;
  rigidControl: Pick<PhaseControlState, 'visible' | 'fieldKey' | 'uniformColor'>;
  requestedField?: string | null;
  appearance?: ParticleAppearance;
}): FrameFields {
  const { seriesKind, phaseControls, rigidControl, requestedField, appearance } = params;
  if (seriesKind === 'unified-dual-phase') {
    const solidField =
      !phaseControls.solid.visible || phaseControls.solid.uniformColor
        ? 'position'
        : phaseControls.solid.fieldKey || 'position';
    const waterField =
      !phaseControls.water.visible || phaseControls.water.uniformColor
        ? 'position'
        : phaseControls.water.fieldKey || 'position';
    const rigidField =
      !rigidControl.visible || rigidControl.uniformColor || !isDefaultField('rigid', rigidControl.fieldKey)
        ? 'position'
        : rigidControl.fieldKey;
    return { solid: solidField, water: waterField, rigid: rigidField };
  }
  const solidHiddenOrUniform =
    !phaseControls.solid.visible ||
    phaseControls.solid.uniformColor ||
    appearance === 'water' ||
    requestedField === '';
  const vtuField = solidHiddenOrUniform
    ? 'position'
    : (requestedField ?? phaseControls.solid.fieldKey) || 'position';
  return { solid: vtuField, water: 'position', rigid: 'position' };
}

export function IndependentResultPreview({
  directory,
  sessionId,
  series,
  nativeFields,
  onSeries: _onSeries,
  children,
}: {
  directory: string;
  sessionId: string;
  series: ImportedResultSeries | null;
  nativeFields?: NativeFields;
  onSeries: (series: ImportedResultSeries | null) => void;
  children: ReactNode;
}) {
  const intl = useIntl();
  const seriesFrameCount = series?.frames.length ?? 0;
  const modelKey = useMemo(() => buildResultModelKey(directory, series), [directory, series]);
  const previewViewKey = modelKey ? postViewStorageKey(modelKey) : undefined;
  const initialStateRef = useRef<ReturnType<typeof readPostProcessState> | null>(null);
  if (!initialStateRef.current) {
    initialStateRef.current = modelKey
      ? readPostProcessState(modelKey, seriesFrameCount)
      : createDefaultPostProcessState(Math.max(1, seriesFrameCount));
    // A workflow revision remounts this preview. Reopening that same revision
    // must preserve subsequent manual choices, including a return to velocity.
    const state = initialStateRef.current;
    if (nativeFields && state.nativeRevision !== nativeFields.revision) {
      for (const target of ['water', 'solid', 'rigid'] as const) {
        const fieldKey = nativeFields.keys[target];
        if (!fieldKey) continue;
        const rigid = target === 'rigid' || (target === 'solid' && series?.selectedSample?.hasSolid === false);
        const control = rigid ? state.rigidControl : state.phaseControls[target];
        const uniformColor = rigid && !isDefaultField('rigid', fieldKey);
        Object.assign(control, { fieldKey: uniformColor ? '' : fieldKey, uniformColor, customRange: null });
      }
      state.nativeRevision = nativeFields.revision;
    }
  }
  const [hydratedModelKey, setHydratedModelKey] = useState<string | null>(modelKey);
  const loadedModelKeyRef = useRef<string | null>(modelKey);
  const selectedIndex = series?.frames.findIndex(f => f.path === series.selected_frame_path) ?? -1;
  const [index, setIndex] = useState(() =>
    selectedIndex >= 0 ? selectedIndex : series?.materialization === 'on_demand' ? 0 : initialStateRef.current!.index
  );
  const [requestedField, setRequestedField] = useState<string | null>(
    () => initialStateRef.current!.requestedField
  );
  const [appearance, setAppearance] = useState<ParticleAppearance>('field');
  const [background, setBackground] = useState<string>();
  const [gridVisible, setGridVisible] = useState(false);
  const [octreeGrid, setOctreeGrid] = useState<{
    seriesKey: string;
    sourcePath: string;
    digest: string;
    grid: ComputationalGrid;
  } | null>(null);
  const octreeGridRef = useRef(octreeGrid);
  octreeGridRef.current = octreeGrid;
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState('');
  // Restoring the original index starts another read. Its success must not
  // erase the failure that terminated the export.
  const [exportError, setExportError] = useState('');
  const restoreIndex = useRef<number | null>(null);
  const [phaseControls, setPhaseControls] = useState<Record<PhaseName, PhaseControlState>>(
    () => initialStateRef.current!.phaseControls
  );
  const [rigidControl, setRigidControl] = useState<PhaseControlState>(
    () => initialStateRef.current!.rigidControl
  );
  const [solidSubTarget, setSolidSubTarget] = useState<SolidSubTarget>('deformable');
  const [legendLayout, setLegendLayout] = useState<LegendLayout>(
    () => initialStateRef.current!.legendLayout
  );
  const [popoverPhase, setPopoverPhase] = useState<PhaseName | null>(null);
  const [playToggleSignal, setPlayToggleSignal] = useState(0);
  const [exportOptions, setExportOptions] = useState<VideoExportOptions>(
    () => initialStateRef.current!.exportOptions
  );
  const [exportProgress, setExportProgress] = useState<VideoExportProgress | null>(null);
  const reader = useMemo(
    () => new FrameReader(window.electron.precisionCad, directory, sessionId, decodeImportedFrame,
      undefined, series?.job_id, series?.manifest_revision),
    [directory, sessionId, modelKey, series?.job_id, series?.manifest_revision]
  );
  const [loaded, setLoaded] = useState<{
    frame: ImportedFrame;
    reader: typeof reader;
    fields: FrameFields | undefined;
  } | null>(null);
  const frame = loaded?.reader === reader ? loaded.frame : null;
  // The reader uses the solid slot for rigid bodies when no deformable solid exists.
  const rigidOnly = frame?.phases
    ? Boolean(frame.phases.rigid && !frame.phases.solid)
    : series?.selectedSample?.hasSolid === false;
  const phaseFields = useMemo(
    () =>
      // Standalone VTU keys are opaque. Let the reader choose its initial columns.
      series?.kind === 'vtu' && requestedField == null && appearance === 'field' &&
      phaseControls.solid.visible && !phaseControls.solid.uniformColor ? undefined :
      buildPhaseFieldsRequest({
        seriesKind: series?.kind,
        phaseControls: rigidOnly ? { ...phaseControls, solid: rigidControl } : phaseControls,
        rigidControl,
        requestedField,
        appearance,
      }),
    [
      series?.kind,
      rigidOnly,
      phaseControls.solid.visible,
      phaseControls.solid.fieldKey,
      phaseControls.solid.uniformColor,
      phaseControls.water.visible,
      phaseControls.water.fieldKey,
      phaseControls.water.uniformColor,
      rigidControl.visible,
      rigidControl.fieldKey,
      rigidControl.uniformColor,
      requestedField,
      appearance,
    ]
  );
  // A path alone cannot confirm a draw after a revision or field change.
  const [drawn, setDrawn] = useState<symbol | null>(null);
  const drawToken = useMemo(() => Symbol(), [loaded, requestedField, phaseControls, rigidControl]);
  const renderedPath = frame && drawn === drawToken && loaded?.fields === phaseFields
    ? frame.source_path : '';
  const seekTarget = useRef<number | null>(null);
  const playbackTarget = useRef<number | null>(null);
  const nextPath = series?.frames[index]?.path;
  const allActivePhasesHidden = useMemo(() => {
    if (!frame?.phases) return false;
    const solidPresent = Boolean(frame.phases.solid);
    const rigidPresent = Boolean(frame.phases.rigid);
    const waterPresent = Boolean(frame.phases.water);
    if (!solidPresent && !rigidPresent && !waterPresent) return false;
    const solidVisible = solidPresent ? phaseControls.solid.visible : false;
    const rigidVisible = rigidPresent && rigidControl.visible;
    const waterVisible = waterPresent ? phaseControls.water.visible : false;
    return !solidVisible && !rigidVisible && !waterVisible;
  }, [frame?.phases, phaseControls.solid.visible, phaseControls.water.visible, rigidControl.visible]);

  const skipWhileAllHidden =
    allActivePhasesHidden && !exporting && Boolean(nextPath && frame?.source_path === nextPath);

  const preparePlayback = useCallback((target: number) => {
    if (skipWhileAllHidden) return;
    const neighbor = series?.frames[target + 1]?.path;
    if (neighbor) reader.prefetch(neighbor, phaseFields, series?.frames[target + 2]?.path);
  }, [reader, series?.frames, phaseFields, skipWhileAllHidden]);
  const advance = useCallback((target: number) => {
    playbackTarget.current = target;
    setIndex(target);
  }, []);
  const seek = useCallback((target: number) => {
    seekTarget.current = target;
    setIndex(target);
  }, []);
  const lastRequestedIndexRef = useRef<number | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const sceneRef = useRef<SimulationScene | null>(null);
  const indexRef = useRef(index);
  const frameRef = useRef(frame);
  const exportFailure = useRef<((error: Error) => void) | null>(null);
  const exportCheck = useRef<(() => void) | null>(null);
  const receipt = { reader, index, loaded, phaseFields, drawToken, renderedPath, requestedField,
    phaseControls, rigidControl, frames: series?.frames };
  const committed = useRef(receipt);
  useLayoutEffect(() => {
    committed.current = receipt;
    exportCheck.current?.();
  });
  const exportCancelRef = useRef<(() => void) | null>(null);
  const exportOptionsRef = useRef(exportOptions);
  indexRef.current = index;
  frameRef.current = frame;
  exportOptionsRef.current = exportOptions;

  const currentFrameName = series?.frames.find(({ path }) => path === frame?.source_path)?.name;
  const stem = frame?.source_path?.split(/[\\/]/).pop()?.toLowerCase().replace(/\.vtu$/, '') ?? '';
  const standalonePhase = stem === 'rigid_state' || stem.includes('_rigid_') ? 'rigid'
    : stem === 'water_state' || stem.endsWith('_water_particles') ? 'water' : 'solid';
  const fields = useMemo(() => standalonePhase === 'rigid'
    ? (frame?.fields ?? []).filter(({ key, label }) => isDefaultField('rigid', label ?? key))
    : frame?.fields ?? [], [frame?.fields, standalonePhase]);
  const field =
    requestedField === '' || (standalonePhase === 'rigid' && !fields.some(f => f.key === requestedField))
      ? ''
      : (fields.find(({ key }) => key === requestedField)?.key ??
        fields.find(({ key, label }) =>
          isDefaultField(standalonePhase, label ?? key) && (!frame?.ranges || key in frame.ranges)
        )?.key ?? '');
  const fieldLabel = fields.find(({ key }) => key === field)?.label ?? field;
  const hasDeformableSolid = Boolean(frame?.phases?.solid);
  const hasRigidSolid = Boolean(frame?.phases?.rigid);
  const hasMixedSolid = hasDeformableSolid && hasRigidSolid;
  const rigidVtu = series?.kind === 'vtu' && standalonePhase === 'rigid' && !hasRigidSolid;
  const hasPhases = !rigidVtu && Boolean(hasDeformableSolid || hasRigidSolid || frame?.phases?.water);

  useLayoutEffect(() => {
    setLoaded(null);
    setOctreeGrid(null);
    setDrawn(null);
    setExportError('');
    setExporting(false);
    setExportProgress(null);
    lastRequestedIndexRef.current = null;
    seekTarget.current = null;
    return () => {
      exportCancelRef.current?.();
      exportCancelRef.current = null;
      exportFailure.current = null;
      exportCheck.current = null;
      reader.clear();
    };
  }, [reader]);

  const onRendered = useCallback(() => {
    if (loaded && committed.current.drawToken === drawToken) setDrawn(drawToken);
  }, [loaded, drawToken]);

  const onFrameError = useCallback((cause: unknown) => {
    const failure = cause instanceof Error ? cause : new Error(String(cause));
    setDrawn(null);
    setExportError('');
    setError(failure.message);
    exportFailure.current?.(failure);
  }, []);

  const onContextRestored = useCallback(() => {
    setError((prev) => (prev === 'WebGL 上下文已丢失。' ? '' : prev));
    if (committed.current.loaded) {
      setDrawn(committed.current.drawToken);
    }
  }, []);

  const handleCanvasReady = useCallback((canvas: HTMLCanvasElement | null) => {
    canvasRef.current = canvas;
  }, []);

  useEffect(() => {
    if (loadedModelKeyRef.current === modelKey) return;
    loadedModelKeyRef.current = modelKey;
    setLoaded(null);
    setDrawn(null);
    setPopoverPhase(null);
    setSolidSubTarget('deformable');
    setExportProgress(null);
    lastRequestedIndexRef.current = null;
    seekTarget.current = null;
    if (!modelKey) {
      const defaults = createDefaultPostProcessState(Math.max(1, seriesFrameCount));
      setIndex(defaults.index);
      setRequestedField(defaults.requestedField);
      setPhaseControls(defaults.phaseControls);
      setRigidControl(defaults.rigidControl);
      setLegendLayout(defaults.legendLayout);
      setExportOptions(defaults.exportOptions);
      setHydratedModelKey(null);
      return;
    }
    const restored = readPostProcessState(modelKey, seriesFrameCount);
    setIndex(selectedIndex >= 0 ? selectedIndex : series?.materialization === 'on_demand' ? 0 : restored.index);
    setRequestedField(restored.requestedField);
    setPhaseControls(restored.phaseControls);
    setRigidControl(restored.rigidControl);
    setLegendLayout(restored.legendLayout);
    setExportOptions(restored.exportOptions);
    setHydratedModelKey(modelKey);
  }, [modelKey, seriesFrameCount, selectedIndex, series?.materialization]);

  useEffect(() => {
    if (selectedIndex >= 0) setIndex(selectedIndex);
  }, [reader, selectedIndex]);

  useEffect(() => {
    if (!modelKey || hydratedModelKey !== modelKey) return;
    writePostProcessState(modelKey, {
      nativeRevision: nativeFields?.revision ?? initialStateRef.current?.nativeRevision,
      phaseControls,
      rigidControl,
      legendLayout,
      requestedField,
      index,
      exportOptions,
    });
  }, [
    modelKey,
    nativeFields?.revision,
    hydratedModelKey,
    phaseControls,
    rigidControl,
    legendLayout,
    requestedField,
    index,
    exportOptions,
  ]);

  useLayoutEffect(() => {
    if (!nextPath || !modelKey || hydratedModelKey !== modelKey) return;
    // Skip pulling new phase payloads while every active phase is hidden (except during export).
    if (skipWhileAllHidden) {
      seekTarget.current = null;
      playbackTarget.current = null;
      return;
    }
    let active = true;
    const controller = new AbortController();
    const prevIdx = lastRequestedIndexRef.current;
    const endpoint = index === 0 || index === seriesFrameCount - 1;
    const direction = index > 0 && (endpoint || (prevIdx !== null && index < prevIdx)) ? -1 : 1;
    lastRequestedIndexRef.current = index;
    if (restoreIndex.current !== index) setExportError('');
    restoreIndex.current = null;
    setError('');
    const continuous = playbackTarget.current === index && prevIdx !== null && index === prevIdx + 1;
    playbackTarget.current = null;
    const read = () => {
      seekTarget.current = null;
      const loading = reader.load(nextPath, phaseFields, false, false, undefined, controller.signal);
      if (continuous) preparePlayback(index);
      void loading
        .then((result) => {
          if (!active || controller.signal.aborted) return;
          if (nativeFields && phaseFields) {
            for (const target of ['water', 'solid', 'rigid'] as const) {
              const key = nativeFields.keys[target];
              if (!key || key !== phaseFields[target]) continue;
              if (target === 'solid' && nextPath === series?.selected_frame_path && series.selectedSample &&
                  series.selectedSample.hasSolid !== Boolean(result.phases?.solid))
                throw new Error('结果帧的固体相与索引不一致。');
              const source = target === 'solid' && !result.phases?.solid ? 'rigid' : target;
              const data = result.phases?.[source];
              const column = data?.cloud.fields?.[key];
              if (!column?.length || column.length !== data?.cloud.count ||
                  !data.fields.some(field => field.key === key))
                throw new Error('当前帧缺少所选结果场。');
            }
          }
          setLoaded({ frame: result, reader, fields: phaseFields });
          const neighbor = series?.frames[index + direction]?.path;
          const following = continuous || endpoint ? series?.frames[index + 2 * direction]?.path : undefined;
          if (neighbor) reader.prefetch(neighbor, phaseFields, following);
        })
        .catch((cause: unknown) => {
          if (!active || controller.signal.aborted) return;
          if (nativeFields) setLoaded(null);
          onFrameError(cause);
        });
    };
    // Keep the thumb responsive while coalescing continuous range input.
    // Playback, registration and export request every frame immediately.
    const timer = seekTarget.current === index ? window.setTimeout(read, 60) : undefined;
    if (timer === undefined) read();
    return () => {
      active = false;
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [skipWhileAllHidden, hydratedModelKey, index, reader, phaseFields, nativeFields, modelKey, nextPath, series?.frames, series?.selected_frame_path, series?.selectedSample, onFrameError, seriesFrameCount, preparePlayback]);

  // On-demand postprocessing octree grid fetch (independent ArrayBuffer) + immediate release when hidden.
  const frameSourcePath = frame?.source_path ?? '';
  const frameHasInlineLeafBoxes = Boolean(
    frame?.computational_domain?.grid?.leaf_boxes_m &&
      frame.computational_domain.grid.leaf_boxes_m.length >= 6
  );
  const frameHasGridMetadata = hasDomainGrid(frame?.computational_domain, 'm');
  useEffect(() => {
    if (!gridVisible || !frameSourcePath || !frameHasGridMetadata || frameHasInlineLeafBoxes) {
      if (!gridVisible) {
        sharedResultMemoryBudget.clearKind('octree', reader.scopeId);
        setOctreeGrid(null);
      }
      return undefined;
    }
    const seriesKey = `${modelKey ?? ''}|${series?.job_id ?? ''}|${series?.manifest_revision ?? ''}`;
    const current = octreeGridRef.current;
    if (current && current.seriesKey === seriesKey && current.sourcePath === frameSourcePath) {
      return undefined;
    }
    let cancelled = false;
    void window.electron.precisionCad
      .request(directory, sessionId, {
        action: 'get_result_octree_grid',
        source_path: frameSourcePath,
        job_id: series?.job_id,
        manifest_revision: series?.manifest_revision,
        binary: true,
      })
      .then((reply) => {
        if (cancelled) return;
        if (!reply.ok) {
          setError(reply.error.message);
          return;
        }
        const hydrated = hydrateBinaryViews(reply);
        if (!hydrated.ok || !('octree_grid' in hydrated.result)) return;
        const g = hydrated.result.octree_grid;
        if (!g.leaf_boxes_m || g.leaf_boxes_m.length < 6) return;
        const nextDigest = typeof g.topology_digest === 'string' ? g.topology_digest : '';
        const prev = octreeGridRef.current;
        const nextOriginOffset = normalizeOriginOffsetM(g.origin_offset_m);
        if (
          prev &&
          prev.seriesKey === seriesKey &&
          nextDigest.length > 0 &&
          prev.digest === nextDigest &&
          JSON.stringify(prev.grid.origin_offset_m ?? null) ===
            JSON.stringify(nextOriginOffset ?? prev.grid.origin_offset_m ?? null)
        ) {
          setOctreeGrid({
            seriesKey,
            sourcePath: frameSourcePath,
            digest: prev.digest,
            grid: prev.grid,
          });
          return;
        }
        const leafCount = g.leaf_count ?? Math.floor(g.leaf_boxes_m.length / 6);
        const nextGrid: ComputationalGrid = {
          kind: g.grid_kind ?? g.kind ?? frame?.computational_domain?.grid?.kind ?? 'octree',
          ...(nextOriginOffset ? { origin_offset_m: nextOriginOffset } : {}),
          leaf_count: leafCount,
          cell_count: g.cell_count ?? leafCount,
          max_level: g.max_level,
          topology_digest: nextDigest || undefined,
          axes_m: g.axes_m,
          leaf_boxes_m: g.leaf_boxes_m,
        };
        sharedResultMemoryBudget.clearKind('octree', reader.scopeId);
        sharedResultMemoryBudget.put(
          buildResultFrameKey({
            scope: reader.scopeId,
            job_id: series?.job_id,
            manifest_revision: series?.manifest_revision,
            source_path: `octree:${frameSourcePath}`,
          }),
          nextGrid,
          {
            scope: reader.scopeId,
            kind: 'octree',
            bytes: measureOctreeGridBytes(nextGrid),
            priority: RESULT_CACHE_PRIORITY.VISIBLE_PHASE,
          }
        );
        setOctreeGrid({
          seriesKey,
          sourcePath: frameSourcePath,
          digest: nextDigest,
          grid: nextGrid,
        });
      })
      .catch((cause: unknown) => {
        if (!cancelled) {
          setError(cause instanceof Error ? cause.message : String(cause));
        }
      });
    return () => {
      cancelled = true;
    };
  }, [
    directory,
    frame?.computational_domain?.grid?.kind,
    frameHasGridMetadata,
    frameHasInlineLeafBoxes,
    frameSourcePath,
    gridVisible,
    modelKey,
    reader.scopeId,
    series?.job_id,
    series?.manifest_revision,
    sessionId,
  ]);

  const effectiveResultDomain = useMemo<ComputationalDomain | undefined>(() => {
    const base = frame?.computational_domain;
    if (!base) return undefined;
    if (!gridVisible || !octreeGrid) return base;
    const seriesKey = `${modelKey ?? ''}|${series?.job_id ?? ''}|${series?.manifest_revision ?? ''}`;
    if (octreeGrid.seriesKey !== seriesKey || octreeGrid.sourcePath !== frame?.source_path) {
      return base;
    }
    return {
      ...base,
      grid: {
        ...base.grid,
        ...octreeGrid.grid,
        ...(octreeGrid.grid.origin_offset_m ?? base.grid?.origin_offset_m
          ? { origin_offset_m: octreeGrid.grid.origin_offset_m ?? base.grid?.origin_offset_m }
          : {}),
      },
    };
  }, [
    frame?.computational_domain,
    frame?.source_path,
    gridVisible,
    modelKey,
    octreeGrid,
    series?.job_id,
    series?.manifest_revision,
  ]);

  const updateRigid = useCallback((patch: Partial<PhaseControlState>) => {
    setRigidControl((prev) => ({
      ...prev, ...patch, ...(patch.uniformColor ? { fieldKey: '', customRange: null } : {}),
    }));
  }, []);

  const updatePhase = useCallback(
    (phase: PhaseName, patch: Partial<PhaseControlState>) => {
      if (phase === 'solid' && rigidOnly) return updateRigid(patch);
      setPhaseControls((prev) => ({
        ...prev,
        [phase]: { ...prev[phase], ...patch },
      }));
    },
    [rigidOnly, updateRigid]
  );

  const activePhaseNames = useMemo<PhaseName[]>(() => {
    if (!frame?.phases) return [];
    const list: PhaseName[] = [];
    if (frame.phases.solid || frame.phases.rigid) list.push('solid');
    if (frame.phases.water) list.push('water');
    return list;
  }, [frame?.phases]);

  const solidSourcePhase: 'solid' | 'rigid' = hasDeformableSolid ? 'solid' : 'rigid';

  const resolvedPhaseMeta = useMemo(() => {
    const out: Partial<
      Record<
        PhaseName,
        {
          ctrl: PhaseControlState;
          sourcePhase: RenderPhaseKey;
          resolvedFieldKey: string;
          resolvedField: ResultField | undefined;
          groups: PhaseFieldOption[];
          activeGroup: PhaseFieldOption | undefined;
          effectiveUniformColor: boolean;
        }
      >
    > = {};
    for (const phase of activePhaseNames) {
      const sourcePhase: RenderPhaseKey = phase === 'solid' ? solidSourcePhase : 'water';
      const pData = frame?.phases?.[sourcePhase];
      if (!pData) continue;
      const ctrl = sourcePhase === 'rigid' ? rigidControl : phaseControls[phase];
      const groups = buildPhaseFieldGroups(pData.fields, intl);
      const resolvedField = resolvePreferredPhaseField(pData, sourcePhase, ctrl.fieldKey);
      const resolvedFieldKey = resolvedField?.key ?? '';
      const activeGroup = groups.find(
        (g) =>
          g.primary.key === resolvedFieldKey ||
          g.components.some((c) => c.field.key === resolvedFieldKey)
      );
      out[phase] = {
        ctrl,
        sourcePhase,
        resolvedFieldKey,
        resolvedField,
        groups,
        activeGroup,
        effectiveUniformColor: ctrl.uniformColor || !resolvedField,
      };
    }
    return out;
  }, [activePhaseNames, frame?.phases, intl, phaseControls, rigidControl, solidSourcePhase]);

  const resolvedRigidMeta = useMemo(() => {
    if (!hasMixedSolid || !frame?.phases?.rigid) return undefined;
    const pData = frame.phases.rigid;
    const groups = buildPhaseFieldGroups(pData.fields, intl);
    const resolvedField = resolvePreferredPhaseField(pData, 'rigid', rigidControl.fieldKey);
    const resolvedFieldKey = resolvedField?.key ?? '';
    const activeGroup = groups.find(
      (g) =>
        g.primary.key === resolvedFieldKey ||
        g.components.some((c) => c.field.key === resolvedFieldKey)
    );
    return {
      ctrl: rigidControl,
      sourcePhase: 'rigid' as const,
      resolvedFieldKey,
      resolvedField,
      groups,
      activeGroup,
      effectiveUniformColor: rigidControl.uniformColor || !resolvedField,
    };
  }, [frame?.phases?.rigid, hasMixedSolid, intl, rigidControl]);

  const scenePhaseOptions = useMemo<
    Partial<Record<RenderPhaseKey, PhaseRenderOptions>> | undefined
  >(() => {
    if (!hasPhases) return undefined;
    const out: Partial<Record<RenderPhaseKey, PhaseRenderOptions>> = {};
    for (const phase of activePhaseNames) {
      const meta = resolvedPhaseMeta[phase];
      if (!meta) continue;
      out[meta.sourcePhase] = {
        visible: meta.ctrl.visible,
        field: meta.effectiveUniformColor ? '' : meta.resolvedFieldKey,
        palette: meta.ctrl.palette,
        opacity: meta.ctrl.opacity,
        uniformColor: meta.effectiveUniformColor,
        range: meta.ctrl.customRange,
      };
    }
    if (resolvedRigidMeta) {
      out.rigid = {
        visible: resolvedRigidMeta.ctrl.visible,
        field: resolvedRigidMeta.effectiveUniformColor ? '' : resolvedRigidMeta.resolvedFieldKey,
        palette: resolvedRigidMeta.ctrl.palette,
        opacity: resolvedRigidMeta.ctrl.opacity,
        uniformColor: resolvedRigidMeta.effectiveUniformColor,
        range: resolvedRigidMeta.ctrl.customRange,
      };
    }
    return out;
  }, [activePhaseNames, hasPhases, resolvedPhaseMeta, resolvedRigidMeta]);
  const preview = useMemo(() => rigidVtu ? rigidPreview(frame, field) : { frame, phaseOptions: scenePhaseOptions },
    [rigidVtu, frame, field, scenePhaseOptions]);

  const phaseLegendConfigs = useMemo<PhaseScaleConfig[]>(() => {
    const configs: PhaseScaleConfig[] = [];
    for (const phase of activePhaseNames) {
      const meta = resolvedPhaseMeta[phase];
      if (!meta) continue;
      if (phase === 'solid' && hasMixedSolid && resolvedRigidMeta) {
        configs.push({
          id: 'solid-deformable',
          phase: 'solid',
          sourcePhase: 'solid',
          subLabel: intl.formatMessage(messages.solidDeformable),
          visible: meta.ctrl.visible,
          field: meta.resolvedFieldKey,
          label: meta.resolvedField?.label ?? meta.resolvedFieldKey,
          unit: meta.resolvedField?.unit,
          palette: meta.ctrl.palette,
          uniformColor: meta.effectiveUniformColor,
          customRange: meta.ctrl.customRange,
          opacity: meta.ctrl.opacity,
        });
        configs.push({
          id: 'solid-rigid',
          phase: 'solid',
          sourcePhase: 'rigid',
          subLabel: intl.formatMessage(messages.solidRigid),
          hideWhenUniform: true,
          visible: resolvedRigidMeta.ctrl.visible,
          field: resolvedRigidMeta.resolvedFieldKey,
          label: resolvedRigidMeta.resolvedField?.label ?? resolvedRigidMeta.resolvedFieldKey,
          unit: resolvedRigidMeta.resolvedField?.unit,
          palette: resolvedRigidMeta.ctrl.palette,
          uniformColor: resolvedRigidMeta.effectiveUniformColor,
          customRange: resolvedRigidMeta.ctrl.customRange,
          opacity: resolvedRigidMeta.ctrl.opacity,
        });
      } else {
        configs.push({
          id: phase,
          phase,
          sourcePhase: meta.sourcePhase,
          visible: meta.ctrl.visible,
          field: meta.resolvedFieldKey,
          label: meta.resolvedField?.label ?? meta.resolvedFieldKey,
          unit: meta.resolvedField?.unit,
          palette: meta.ctrl.palette,
          uniformColor: meta.effectiveUniformColor,
          customRange: meta.ctrl.customRange,
          opacity: meta.ctrl.opacity,
        });
      }
    }
    return configs;
  }, [activePhaseNames, hasMixedSolid, intl, resolvedPhaseMeta, resolvedRigidMeta]);

  const mixedSolidControls = useMemo<MixedSolidPopoverControls | undefined>(() => {
    if (!hasMixedSolid || !resolvedPhaseMeta.solid || !resolvedRigidMeta) return undefined;
    const activeMeta = solidSubTarget === 'rigid' ? resolvedRigidMeta : resolvedPhaseMeta.solid;
    const applyPatch = (patch: Partial<PhaseControlState>) => {
      if (solidSubTarget === 'rigid') {
        updateRigid(patch);
      } else {
        updatePhase('solid', patch);
      }
    };
    return {
      activeTarget: solidSubTarget,
      onSelectTarget: setSolidSubTarget,
      deformableVisible: resolvedPhaseMeta.solid.ctrl.visible,
      rigidVisible: resolvedRigidMeta.ctrl.visible,
      onToggleVisibility: (target) => {
        if (target === 'rigid') {
          updateRigid({ visible: !resolvedRigidMeta.ctrl.visible });
        } else {
          updatePhase('solid', { visible: !resolvedPhaseMeta.solid!.ctrl.visible });
        }
      },
      fieldGroups: activeMeta.groups.map((g) => ({
        id: g.id,
        label: g.label,
        primaryKey: g.primary.key,
        components: g.components.map((c) => ({
          key: c.field.key,
          label: componentDisplayLabel(c.suffix, intl),
        })),
      })),
      activeGroupId: activeMeta.activeGroup?.id ?? '',
      activeFieldKey: activeMeta.resolvedFieldKey,
      uniformColor: activeMeta.effectiveUniformColor,
      onFieldChange: (val) => {
        if (val === '__uniform__') {
          applyPatch({ uniformColor: true });
        } else {
          const nextGroup = activeMeta.groups.find((g) => g.id === val);
          if (nextGroup) {
            applyPatch({
              uniformColor: false,
              fieldKey: nextGroup.primary.key,
              customRange: null,
            });
          }
        }
      },
      onComponentChange: (fieldKey) => {
        applyPatch({ fieldKey, customRange: null });
      },
    };
  }, [
    hasMixedSolid,
    intl,
    resolvedPhaseMeta.solid,
    resolvedRigidMeta,
    solidSubTarget,
    updatePhase,
    updateRigid,
  ]);

  const drawCompositeFrame = useCallback(
    (
      outputCanvas: HTMLCanvasElement,
      outputContext: globalThis.CanvasRenderingContext2D,
      overlay?: Pick<VideoExportOptions, 'includeTimeHud' | 'includeLegend' | 'watermarkText'>,
      skipCanvasFlush = false
    ) => {
      const srcCanvas = canvasRef.current;
      const curFrame = frameRef.current;
      if (!srcCanvas) return;
      const showHud = overlay?.includeTimeHud ?? true;
      const showLegend = overlay?.includeLegend ?? true;
      const watermark = (overlay?.watermarkText ?? '').trim();

      outputContext.clearRect(0, 0, outputCanvas.width, outputCanvas.height);
      outputContext.imageSmoothingEnabled = true;
      outputContext.imageSmoothingQuality = 'high';
      if (!skipCanvasFlush) {
        renderCanvasNow(srcCanvas);
      }
      outputContext.drawImage(srcCanvas, 0, 0, outputCanvas.width, outputCanvas.height);
      const pixelScale = srcCanvas.width / Math.max(1, srcCanvas.clientWidth || srcCanvas.width);
      const outputScale = outputCanvas.width / Math.max(1, srcCanvas.width);
      const s = pixelScale * outputScale;
      const palTheme = viewportPalette(background ?? themeDefaultDisplay().background);
      outputContext.save();
      if (showHud && curFrame && Number.isFinite(curFrame.time)) {
        const stampX = 14 * s;
        const stampY = 12 * s;
        outputContext.fillStyle = palTheme.accent;
        outputContext.fillRect(stampX, stampY, 2 * s, 11 * s);
        outputContext.font = `600 ${12 * s}px ui-monospace, SFMono-Regular, Menlo, monospace`;
        outputContext.fillStyle = palTheme.text;
        outputContext.textAlign = 'left';
        outputContext.fillText(
          `T = ${intl.formatNumber(curFrame.time as number, { minimumFractionDigits: 3, maximumFractionDigits: 3 })} ${curFrame.time_unit ?? 's'}`,
          stampX + 6 * s,
          stampY + 10 * s
        );
        if (curFrame.step !== undefined) {
          outputContext.font = `500 ${10 * s}px ui-monospace, SFMono-Regular, Menlo, monospace`;
          outputContext.fillStyle = palTheme.muted;
          outputContext.fillText(`STEP ${curFrame.step}`, stampX + 6 * s, stampY + 23 * s);
        }
      }

      if (watermark) {
        outputContext.font = `500 ${10.5 * s}px system-ui, -apple-system, sans-serif`;
        outputContext.fillStyle = palTheme.muted;
        outputContext.textAlign = 'left';
        outputContext.fillText(watermark, 14 * s, outputCanvas.height - 16 * s);
      }

      const drawLegendBar = (
        title: string,
        unit: string | undefined,
        stops: readonly string[],
        range: [number, number] | null,
        x: number,
        y: number,
        w: number
      ) => {
        outputContext.font = `600 ${11.5 * s}px system-ui, -apple-system, sans-serif`;
        outputContext.fillStyle = palTheme.text;
        outputContext.textAlign = 'left';
        outputContext.fillText(title, x, y + 10 * s);
        if (unit) {
          outputContext.font = `500 ${10 * s}px ui-monospace, SFMono-Regular, Menlo, monospace`;
          outputContext.fillStyle = palTheme.muted;
          outputContext.textAlign = 'right';
          outputContext.fillText(unit, x + w, y + 10 * s);
        }
        const barY = y + 15 * s;
        const barH = 6 * s;
        const grad = outputContext.createLinearGradient(x, 0, x + w, 0);
        stops.forEach((c, idx) => grad.addColorStop(idx / Math.max(1, stops.length - 1), c));
        outputContext.fillStyle = range && range[0] !== range[1] ? grad : stops[Math.floor(stops.length / 2)];
        outputContext.fillRect(x, barY, w, barH);
        outputContext.strokeStyle = palTheme.barStroke;
        outputContext.strokeRect(x, barY, w, barH);
        if (range) {
          const span = range[1] - range[0];
          const fracs = span === 0 ? [0] : [0, 0.5, 1];
          outputContext.font = `500 ${10 * s}px ui-monospace, SFMono-Regular, Menlo, monospace`;
          for (const f of fracs) {
            const tx = x + w * f;
            outputContext.fillStyle = palTheme.tick;
            outputContext.fillRect(tx, barY + barH, 1 * s, 4 * s);
            const val = range[0] + span * f;
            outputContext.fillStyle = palTheme.text;
            outputContext.textAlign = f === 0 ? 'left' : f === 1 ? 'right' : 'center';
            outputContext.fillText(formatScaleNumber(val, span || 1), tx, barY + barH + 14 * s);
          }
        }
      };

      if (showLegend && curFrame && hasPhases) {
        const visibleLegends = phaseLegendConfigs.filter((c) => c.visible && !c.uniformColor);
        const barW = 204 * s;
        const rightMargin = 16 * s;
        let baseBottom = outputCanvas.height - 18 * s;
        for (let i = visibleLegends.length - 1; i >= 0; i -= 1) {
          const cfg = visibleLegends[i];
          const pData = curFrame.phases?.[cfg.sourcePhase ?? cfg.phase];
          const range =
            cfg.customRange ?? pData?.ranges?.[cfg.field] ?? pData?.cloud?.ranges?.[cfg.field] ?? null;
          const basePrefix = intl.formatMessage(
            cfg.sourcePhase === 'rigid' && !cfg.subLabel
              ? messages.solidRigid
              : cfg.phase === 'solid'
                ? messages.solidPhase
                : messages.waterPhase
          );
          const phasePrefix = cfg.subLabel ? `${basePrefix} (${cfg.subLabel})` : basePrefix;
          const blockH = 44 * s;
          baseBottom -= blockH;
          drawLegendBar(
            `${phasePrefix} · ${cfg.label}`,
            cfg.unit,
            getPalette(cfg.palette).stops,
            range,
            outputCanvas.width - rightMargin - barW,
            baseBottom,
            barW
          );
          baseBottom -= 8 * s;
        }
      } else if (showLegend && curFrame && field && appearance === 'field') {
        const range =
          curFrame.ranges?.[field] ??
          curFrame.cloud?.ranges?.[field] ??
          fieldRange(curFrame.points, field);
        const barW = 204 * s;
        drawLegendBar(
          fieldLabel,
          fields.find((item) => item.key === field)?.unit,
          FIELD_COLORS,
          range,
          outputCanvas.width - 16 * s - barW,
          outputCanvas.height - 62 * s,
          barW
        );
      }
      outputContext.restore();
    },
    [appearance, background, field, fieldLabel, fields, hasPhases, intl, phaseLegendConfigs]
  );

  const saveScreenshot = useCallback(
    async (prefs: ViewportCapturePreferences) => {
      const srcCanvas = canvasRef.current;
      const curFrame = frameRef.current;
      if (!srcCanvas || !curFrame || exporting) return;
      setError('');
      const meta = getScreenshotFormatMeta(prefs.format);
      const stem = `particraft-result-step-${curFrame.step ?? indexRef.current + 1}`;
      try {
        if (prefs.format === 'svg') {
          const scene = sceneRef.current;
          if (!scene) throw new Error('三维场景尚未就绪');
          const legends: SvgLegendSpec[] = [];
          if (hasPhases) {
            for (const cfg of phaseLegendConfigs) {
              if (!cfg.visible || cfg.uniformColor) continue;
              const pData = curFrame.phases?.[cfg.sourcePhase ?? cfg.phase];
              const range =
                cfg.customRange ??
                pData?.ranges?.[cfg.field] ??
                pData?.cloud?.ranges?.[cfg.field] ??
                null;
              if (!range) continue;
              const pal = getPalette(cfg.palette);
              const stops = pal.stops.map((c, idx) => ({
                offset: pal.stops.length > 1 ? idx / (pal.stops.length - 1) : 0,
                color: c,
              }));
              const svgPrefix = cfg.subLabel
                ? cfg.subLabel
                : cfg.sourcePhase === 'rigid'
                  ? intl.formatMessage(messages.solidRigid)
                  : undefined;
              const span = Math.abs(range[1] - range[0]);
              const scaleSpan = span > 0 ? span : Math.abs(range[0]) || 1;
              legends.push({
                id: cfg.id ?? cfg.phase,
                label: svgPrefix ? `${svgPrefix} · ${cfg.label}` : cfg.label,
                unit: cfg.unit,
                minText: formatScaleNumber(range[0], scaleSpan),
                midText: formatScaleNumber((range[0] + range[1]) * 0.5, scaleSpan),
                maxText: formatScaleNumber(range[1], scaleSpan),
                stops,
              });
            }
          } else if (field && appearance === 'field') {
            const range =
              curFrame.ranges?.[field] ??
              curFrame.cloud?.ranges?.[field] ??
              fieldRange(curFrame.points, field);
            if (range) {
              const stops = FIELD_COLORS.map((c, idx) => ({
                offset: FIELD_COLORS.length > 1 ? idx / (FIELD_COLORS.length - 1) : 0,
                color: c,
              }));
              const span = Math.abs(range[1] - range[0]);
              const scaleSpan = span > 0 ? span : Math.abs(range[0]) || 1;
              legends.push({
                id: field,
                label: fieldLabel,
                unit: fields.find((item) => item.key === field)?.unit,
                minText: formatScaleNumber(range[0], scaleSpan),
                midText: formatScaleNumber((range[0] + range[1]) * 0.5, scaleSpan),
                maxText: formatScaleNumber(range[1], scaleSpan),
                stops,
              });
            }
          }
          const timeHudText = Number.isFinite(curFrame.time)
            ? `T = ${Number(curFrame.time).toPrecision(4)} ${curFrame.time_unit ?? 's'}${curFrame.step !== undefined ? ` · STEP ${curFrame.step}` : ''}`
            : undefined;
          const svg = scene.exportSvg({
            mode: prefs.svgMode,
            scale: prefs.scale,
            legends,
            timeHudText,
          });
          const dialog = await window.electron.showSaveDialog({
            title: intl.formatMessage(messages.screenshot),
            defaultPath: `${stem}.${meta.extension}`,
            filters: [{ name: meta.filterName, extensions: [meta.extension] }],
          });
          if (dialog.canceled || !dialog.filePath) return;
          const ok = await window.electron.writeBinaryFile(
            dialog.filePath,
            new TextEncoder().encode(svg)
          );
          if (!ok) throw new Error('写入矢量图文件失败');
          return;
        }

        const restore = renderCanvasNow(srcCanvas, prefs.scale);
        let blob: Blob | null = null;
        try {
          const outputCanvas = document.createElement('canvas');
          outputCanvas.width = Math.max(1, srcCanvas.width);
          outputCanvas.height = Math.max(1, srcCanvas.height);
          const ctx = outputCanvas.getContext('2d');
          if (!ctx) throw new Error('无法创建截图画布');
          drawCompositeFrame(
            outputCanvas,
            ctx,
            {
              includeTimeHud: true,
              includeLegend: true,
              watermarkText: exportOptionsRef.current.watermarkText,
            },
            true
          );
          blob = await exportCanvasToFormatBlob(
            outputCanvas,
            prefs.format,
            background ?? themeDefaultDisplay().background
          );
        } finally {
          restore?.();
        }
        if (!blob) throw new Error(`生成 ${meta.shortLabel} 截图失败`);
        const dialog = await window.electron.showSaveDialog({
          title: intl.formatMessage(messages.screenshot),
          defaultPath: `${stem}.${meta.extension}`,
          filters: [{ name: meta.filterName, extensions: [meta.extension] }],
        });
        if (dialog.canceled || !dialog.filePath) return;
        const bytes = new Uint8Array(await blob.arrayBuffer());
        const ok = await window.electron.writeBinaryFile(dialog.filePath, bytes);
        if (!ok) throw new Error('写入截图文件失败');
      } catch (cause) {
        setError(cause instanceof Error ? cause.message : String(cause));
      }
    },
    [appearance, background, drawCompositeFrame, exporting, field, fieldLabel, fields, hasPhases, intl, phaseLegendConfigs]
  );

  const exportSeriesVideo = useCallback(
    async (
      format: VideoExportFormat,
      speed: number,
      resolution: VideoExportResolution
    ) => {
      const srcCanvas = canvasRef.current;
      const framesList = series?.frames ?? [];
      if (!srcCanvas || framesList.length < 2 || exporting || exportCancelRef.current) return null;

      if (error && !committed.current.renderedPath) return null;
      const fallbackTimeUnit = frameRef.current?.time_unit ?? 's';

      if (format !== 'gif' && typeof VideoEncoder === 'undefined') {
        setError('当前环境不支持视频逐帧编码。');
        return null;
      }

      const outputCanvas = document.createElement('canvas');
      const targetHeight =
        resolution === 'source' ? srcCanvas.height : Number.parseInt(resolution, 10);
      const aspect = srcCanvas.width / Math.max(1, srcCanvas.height);
      outputCanvas.height = Math.max(1, targetHeight || srcCanvas.height);
      outputCanvas.width = Math.max(1, Math.round(outputCanvas.height * aspect));
      // AVC 4:2:0 requires even dimensions.
      if (format === 'mp4') {
        outputCanvas.width += outputCanvas.width % 2;
        outputCanvas.height += outputCanvas.height % 2;
      }
      const outputContext = outputCanvas.getContext('2d');
      if (!outputContext) {
        setError('无法创建视频导出画布。');
        return null;
      }

      const originalIndex = committed.current.index;
      const initial = committed.current;
      const paths = framesList.map(item => item.path);
      let cancelled = false;
      let failure: Error | undefined;
      let rejectCancel!: (error: Error) => void;
      const cancellation = new Promise<never>((_, reject) => { rejectCancel = reject; });
      void cancellation.catch(() => undefined);
      const fail = (cause: Error) => {
        if (failure || exportFailure.current !== fail) return;
        failure = cause;
        rejectCancel(cause);
        reader.cancel();
      };
      const cancelExport = () => {
        cancelled = true;
        fail(new Error('导出已取消'));
      };
      exportCancelRef.current = cancelExport;
      exportFailure.current = fail;
      let target = originalIndex;
      let previousTarget = originalIndex;
      let captured: symbol | undefined;
      let waitingForDraw: (() => void) | undefined;
      const check = () => {
        if (failure) throw failure;
        const view = committed.current;
        const path = paths[target];
        if (exportFailure.current !== fail || !path || canvasRef.current !== srcCanvas ||
            view.reader !== reader || view.phaseFields !== initial.phaseFields ||
            view.requestedField !== initial.requestedField || view.phaseControls !== initial.phaseControls ||
            view.rigidControl !== initial.rigidControl || view.frames?.[target]?.path !== path) {
          throw new Error('目标帧已改变，导出已中止。');
        }
        const ready = view.index === target && view.renderedPath === path &&
          view.loaded?.reader === reader && view.loaded.fields === initial.phaseFields &&
          (!series?.job_id || (view.loaded.frame.job_id === series.job_id &&
            view.loaded.frame.manifest_revision === series.manifest_revision));
        if (captured && (!ready || captured !== view.drawToken)) {
          throw new Error('目标帧已改变，导出已中止。');
        }
        if (waitingForDraw && view.index !== target && view.index !== previousTarget) {
          throw new Error('目标帧已改变，导出已中止。');
        }
        if (ready && waitingForDraw) {
          captured = view.drawToken;
          waitingForDraw();
          waitingForDraw = undefined;
        }
      };
      exportCheck.current = () => {
        try { check(); } catch (cause) { fail(cause as Error); }
      };
      const guard = async <T,>(operation: Promise<T>) => {
        const result = await Promise.race([operation, cancellation]);
        check();
        return result;
      };
      const verify = async () => {
        check();
        if (!captured) throw new Error('目标帧尚未绘制。');
        try {
          await guard(reader.verify(paths[target]));
        } catch (cause) {
          if (!failure) onFrameError(cause);
          throw cause;
        }
      };
      const waitForFrameRendered = async (targetIdx: number) => {
        previousTarget = target;
        target = targetIdx;
        captured = undefined;
        let timeout: number | undefined;
        try {
          await guard(new Promise<void>((resolve, reject) => {
            timeout = window.setTimeout(() => reject(new Error('等待结果帧渲染超时')), 90_000);
            waitingForDraw = resolve;
            setIndex(target);
            check(); // Same index / already displayed: no React commit is required.
          }));
          await verify();
        } finally {
          waitingForDraw = undefined;
          window.clearTimeout(timeout);
        }
      };

      setExportError('');
      setExporting(true);
      setExportProgress(null);
      setError('');
      let video: ScheduledVideoStream | undefined;
      try {
        const opts = exportOptionsRef.current;
        const startIdx = Math.max(0, Math.min(framesList.length - 1, (opts.startFrame || 1) - 1));
        const endIdx = Math.max(
          startIdx,
          Math.min(framesList.length - 1, (opts.endFrame || framesList.length) - 1)
        );
        const baseIndices: number[] = [];
        for (let i = startIdx; i <= endIdx; i += 1) baseIndices.push(i);

        let sequenceIndices: number[];
        if (opts.sequenceMode === 'reverse') {
          sequenceIndices = [...baseIndices].reverse();
        } else if (opts.sequenceMode === 'pingpong' && baseIndices.length > 2) {
          sequenceIndices = [...baseIndices, ...baseIndices.slice(1, -1).reverse()];
        } else {
          sequenceIndices = baseIndices;
        }

        const gifMaxWidth = opts.quality === 'ultra' ? 1080 : opts.quality === 'high' ? 800 : 640;
        const gifMaxHeight = opts.quality === 'ultra' ? 640 : opts.quality === 'high' ? 450 : 360;
        const gifScale =
          resolution === 'source'
            ? Math.min(1, gifMaxWidth / outputCanvas.width, gifMaxHeight / outputCanvas.height)
            : 1;
        const gifCanvas = document.createElement('canvas');
        gifCanvas.width = Math.max(1, Math.round(outputCanvas.width * gifScale));
        gifCanvas.height = Math.max(1, Math.round(outputCanvas.height * gifScale));
        const gifContext = gifCanvas.getContext('2d');
        if (gifContext) {
          gifContext.imageSmoothingEnabled = true;
          gifContext.imageSmoothingQuality = 'high';
        }

        const pixelsPerFrame = Math.max(1, gifCanvas.width * gifCanvas.height * 4);
        const gifMemoryFrameLimit = Math.max(
          8,
          Math.min(resolution === '1080' ? 60 : 120, Math.floor((180 * 1024 * 1024) / pixelsPerFrame))
        );
        if (format === 'gif' && sequenceIndices.length > gifMemoryFrameLimit) {
          throw new Error('GIF 超出内存预算，请缩短帧范围或改用 WebM。');
        }
        const schedule = buildSequenceGifSchedule(
          sequenceIndices,
          framesList,
          fallbackTimeUnit,
          opts.fps,
          speed,
          format === 'gif' ? gifMemoryFrameLimit : sequenceIndices.length
        );
        const exportIndices = schedule.map((s) => s.frameIndex);
        const exportDurationsMs = schedule.map((s) => s.delayMs);

        const gif = format === 'gif' ? createGifStreamEncoder() : undefined;
        const videoBitsPerSecond =
          opts.quality === 'ultra' ? 20_000_000 : opts.quality === 'high' ? 10_000_000 : 4_000_000;

        for (const [pos, frameIdx] of exportIndices.entries()) {
          setExportProgress({
            current: pos + 1,
            total: exportIndices.length,
            stage: 'rendering',
          });
          await waitForFrameRendered(frameIdx);
          check();
          drawCompositeFrame(outputCanvas, outputContext, opts);
          if (format !== 'gif') {
            video ??= new ScheduledVideoStream(outputCanvas, videoBitsPerSecond, fail, format);
            await guard(video.add(exportDurationsMs[pos]));
          } else {
            if (!gifContext) throw new Error('无法创建 GIF 编码画布');
            gifContext.clearRect(0, 0, gifCanvas.width, gifCanvas.height);
            gifContext.drawImage(outputCanvas, 0, 0, gifCanvas.width, gifCanvas.height);
            gif!.add(gifContext.getImageData(0, 0, gifCanvas.width, gifCanvas.height), exportDurationsMs[pos]);
          }
        }
        setExportProgress({
          current: exportIndices.length,
          total: exportIndices.length,
          stage: 'encoding',
        });
        const blob = video
          ? await guard(video.finish(exportIndices.length))
          : new Blob([gif!.finish()], { type: 'image/gif' });
        await verify();
        if (blob.size < 128) throw new Error('生成的视频文件为空，请改用 GIF 重试');
        const ext = format === 'gif' ? 'gif' : format;
        const result = await guard(window.electron.showSaveDialog({
          title: '导出结果视频',
          defaultPath: `particraft-result-${new Date().toISOString().replace(/[:.]/g, '-')}.${ext}`,
          filters: [{ name: format === 'gif' ? 'GIF 动画' : `${format.toUpperCase()} 视频`, extensions: [ext] }],
        }));
        if (!result.canceled && result.filePath) {
          const bytes = new Uint8Array(await guard(blob.arrayBuffer()));
          await verify();
          check();
          const saved = await window.electron.writeBinaryFile(result.filePath, bytes);
          if (!saved) throw new Error('无法写入导出文件');
          return result.filePath;
        }
        return null;
      } catch (cause) {
        if (!cancelled && exportFailure.current === fail) {
          fail(cause instanceof Error ? cause : new Error(String(cause)));
          setExportError(failure?.message ?? String(cause));
        }
        return null;
      } finally {
        video?.close();
        if (exportCancelRef.current === cancelExport) {
          exportCancelRef.current = null;
          exportCheck.current = null;
          exportFailure.current = null;
          setExporting(false);
          setExportProgress(null);
          restoreIndex.current = indexRef.current === originalIndex ? null : originalIndex;
          setIndex(originalIndex);
        }
      }
    },
    [drawCompositeFrame, exporting, error, series?.frames, series?.job_id, series?.manifest_revision, reader, onFrameError]
  );

  const waiting = !!(nextPath && !skipWhileAllHidden && renderedPath !== nextPath && !error);
  const playbackReady = Boolean(nextPath && (skipWhileAllHidden || renderedPath === nextPath));
  const [showWaitingHud, setShowWaitingHud] = useState(false);
  useEffect(() => {
    if (!waiting) {
      setShowWaitingHud(false);
      return;
    }
    const timer = window.setTimeout(() => {
      setShowWaitingHud(true);
    }, 220);
    return () => window.clearTimeout(timer);
  }, [waiting]);
  const statusHudText = showWaitingHud
    ? intl.locale.startsWith('zh')
      ? '正在读取并绘制目标帧…'
      : 'Loading and drawing requested frame…'
    : series?.manifest_complete === false
      ? intl.locale.startsWith('zh')
        ? '部分结果'
        : 'Partial results'
      : null;
  const timeText =
    frame && Number.isFinite(frame.time)
      ? `${intl.formatNumber(frame.time as number, { minimumFractionDigits: 3, maximumFractionDigits: 3 })} ${frame.time_unit ?? 's'}`
      : undefined;
  const allPhasesHidden =
    hasPhases &&
    activePhaseNames.length > 0 &&
    (!hasDeformableSolid || !phaseControls.solid.visible) &&
    (!hasRigidSolid || !rigidControl.visible) &&
    (!frame?.phases?.water || !phaseControls.water.visible);
  const hasBottomDock =
    hasPhases || (series?.frames.length ?? 0) > 1 || (fields.length > 0 && appearance === 'field');
  const orientationBottomInset = hasPhases ? 92 : hasBottomDock ? 82 : 12;

  return (
    <div className={`flex min-w-0 flex-col ${series ? 'h-full min-h-0 flex-1' : 'space-y-3'}`}>
      {(exportError || error) && (
        <p role="alert" className="mx-3 mt-2 break-words text-xs text-text-danger">
          {exportError || error}
        </p>
      )}

      {!series ? (
        <div
          className="flex flex-1 flex-col items-center justify-center gap-3.5 px-6 py-10 text-center"
          data-testid="post-process-empty-state"
        >
          <div className="flex h-11 w-11 items-center justify-center rounded-xl border border-border-primary bg-background-secondary/70 text-text-secondary">
            <BarChart3 className="h-5 w-5" strokeWidth={1.6} aria-hidden="true" />
          </div>
          <div className="max-w-[280px] space-y-1">
            <div className="text-xs font-medium text-text-primary">
              {intl.formatMessage(messages.emptyTitle)}
            </div>
            <p className="text-xs leading-relaxed text-text-secondary">
              {intl.formatMessage(messages.emptyDesc)}
            </p>
          </div>
          <div className="sr-only">{children}</div>
        </div>
      ) : (
        <section
          className="relative flex min-h-0 flex-1 flex-col overflow-hidden p-2 outline-none"
          aria-busy={waiting}
          data-testid="independent-vtu-result"
          data-frame-source={renderedPath && renderedPath === nextPath ? currentFrameName : undefined}
          data-rendered-revision={renderedPath && renderedPath === nextPath ? frame?.manifest_revision : undefined}
          data-rendered-job={renderedPath && renderedPath === nextPath ? frame?.job_id : undefined}
          data-rendered-path={renderedPath && renderedPath === nextPath ? renderedPath : undefined}
          tabIndex={-1}
          onKeyDown={(event) => {
            if (exporting || series.frames.length < 2) return;
            const target = event.target as HTMLElement | null;
            if (target && ['INPUT', 'SELECT', 'TEXTAREA', 'BUTTON'].includes(target.tagName)) return;
            if (event.key === 'ArrowLeft') {
              event.preventDefault();
              setIndex((current) => Math.max(0, current - 1));
            } else if (event.key === 'ArrowRight') {
              event.preventDefault();
              setIndex((current) => Math.min(series.frames.length - 1, current + 1));
            } else if (event.key === 'Home') {
              event.preventDefault();
              setIndex(0);
            } else if (event.key === 'End') {
              event.preventDefault();
              setIndex(series.frames.length - 1);
            } else if (event.key === ' ') {
              event.preventDefault();
              setPlayToggleSignal((value) => value + 1);
            }
          }}
        >
          <div className="relative min-h-0 flex-1">
            <ParticlePreview
              key={previewViewKey ?? 'default'}
              fill
              fitOffscreenFrames
              bottomInset={orientationBottomInset}
              exporting={exporting}
              onCanvasReady={handleCanvasReady}
              onSceneReady={(scene) => {
                sceneRef.current = scene;
              }}
              {...preview}
              domain={effectiveResultDomain}
              field={hasPhases ? undefined : field}
              step={frame?.step}
              time={frame?.time}
              timeUnit={frame?.time_unit ?? 's'}
              viewKey={previewViewKey}
              onAppearanceChange={setAppearance}
              onBackgroundChange={setBackground}
              onGridVisibleChange={setGridVisible}
              onReady={onRendered}
              onRenderError={onFrameError}
              onContextRestored={onContextRestored}
              onCapture={(prefs) => void saveScreenshot(prefs)}
              screenshotDisabled={exporting || !frame || waiting}
            >
              {statusHudText && (
                <div
                  aria-live="polite"
                  data-testid="result-frame-status-hud"
                  className="viewport-panel viewport-text viewport-border pointer-events-none absolute left-1/2 top-3 z-10 -translate-x-1/2 whitespace-nowrap rounded-full border px-2.5 py-0.5 text-xs font-medium tabular-nums shadow-sm backdrop-blur-md"
                >
                  {statusHudText}
                </div>
              )}
              {allPhasesHidden && (
                <div
                  role="status"
                  className="viewport-panel viewport-text viewport-border pointer-events-auto absolute left-1/2 top-1/2 z-[12] flex -translate-x-1/2 -translate-y-1/2 flex-col items-center gap-2 rounded-xl border px-4 py-3 text-center text-xs shadow-lg backdrop-blur-md"
                >
                  <span className="viewport-muted">{intl.formatMessage(messages.allPhasesHidden)}</span>
                  <button
                    type="button"
                    onClick={() => {
                      setPhaseControls((prev) => ({
                        solid: { ...prev.solid, visible: true },
                        water: { ...prev.water, visible: true },
                      }));
                      setRigidControl((prev) => ({ ...prev, visible: true }));
                    }}
                    className="rounded-md bg-[var(--viewport-accent,#2563eb)] px-3 py-1 text-xs font-medium text-[var(--viewport-accent-fg,#ffffff)] transition-opacity hover:opacity-90"
                  >
                    {intl.formatMessage(messages.showAllPhases)}
                  </button>
                </div>
              )}

              {hasPhases ? (
                <>
                  <DualPhaseLegendGroup
                    frame={frame}
                    phases={phaseLegendConfigs}
                    layout={legendLayout}
                    background={background}
                    onOpenPopover={(phase, subTarget) => {
                      if (phase === 'solid' && subTarget && hasMixedSolid) {
                        if (popoverPhase === 'solid' && solidSubTarget === subTarget) {
                          setPopoverPhase(null);
                        } else {
                          setSolidSubTarget(subTarget);
                          setPopoverPhase('solid');
                        }
                        return;
                      }
                      setPopoverPhase((current) => (current === phase ? null : phase));
                    }}
                  />
                  {popoverPhase && (
                    <ScaleSettingsPopover
                      activePhase={popoverPhase}
                      phases={phaseLegendConfigs}
                      frame={frame}
                      layout={legendLayout}
                      mixedSolidControls={mixedSolidControls}
                      onSelectPhase={setPopoverPhase}
                      onPaletteChange={(phase, palette) => {
                        if (phase === 'solid' && hasMixedSolid && solidSubTarget === 'rigid') {
                          updateRigid({ palette });
                        } else {
                          updatePhase(phase, { palette });
                        }
                      }}
                      onCustomRangeChange={(phase, customRange) => {
                        if (phase === 'solid' && hasMixedSolid && solidSubTarget === 'rigid') {
                          updateRigid({ customRange });
                        } else {
                          updatePhase(phase, { customRange });
                        }
                      }}
                      onOpacityChange={(phase, opacity) => {
                        if (phase === 'solid' && hasMixedSolid && solidSubTarget === 'rigid') {
                          updateRigid({ opacity });
                        } else {
                          updatePhase(phase, { opacity });
                        }
                      }}
                      onLayoutChange={setLegendLayout}
                      onResetDefaults={() => {
                        setPhaseControls(createDefaultPhaseControls());
                        setRigidControl(createDefaultRigidControl());
                        setLegendLayout('horiz-stack');
                      }}
                      onClose={() => setPopoverPhase(null)}
                    />
                  )}
                  <div
                    className="no-drag viewport-panel viewport-text viewport-border pointer-events-auto absolute inset-x-3 bottom-3 z-[8] flex flex-col overflow-visible rounded-2xl border shadow-lg backdrop-blur-lg"
                    data-testid="dual-phase-dock"
                  >
                    <div className="flex flex-nowrap items-center justify-between gap-2 overflow-hidden border-b viewport-border px-2 py-1.5 text-xs">
                      {activePhaseNames.map((phase, idx) => {
                        const meta = resolvedPhaseMeta[phase];
                        if (!meta) return null;
                        const { ctrl, groups, activeGroup } = meta;
                        const pal = getPalette(ctrl.palette);
                        const phaseTitle = intl.formatMessage(
                          meta.sourcePhase === 'rigid'
                            ? messages.solidRigid
                            : phase === 'solid'
                              ? messages.solidPhase
                              : messages.waterPhase
                        );
                        const phaseCount =
                          phase === 'solid' && hasMixedSolid
                            ? (frame?.phases?.solid?.totalCount ??
                                frame?.phases?.solid?.cloud.count ??
                                0) +
                              (frame?.phases?.rigid?.totalCount ??
                                frame?.phases?.rigid?.cloud.count ??
                                0)
                            : (frame?.phases?.[meta.sourcePhase]?.totalCount ??
                                frame?.phases?.[meta.sourcePhase]?.cloud.count ??
                                0);
                        const channelVisible =
                          phase === 'solid' && hasMixedSolid
                            ? ctrl.visible || rigidControl.visible
                            : ctrl.visible;
                        const fieldSelectLabel = meta.effectiveUniformColor
                          ? intl.formatMessage(messages.uniform)
                          : (activeGroup?.label ?? '');
                        const activeComp = activeGroup?.components.find(
                          (c) => c.field.key === meta.resolvedFieldKey
                        );
                        const compSelectLabel = activeComp
                          ? componentDisplayLabel(activeComp.suffix, intl)
                          : '';
                        return (
                          <div
                            key={phase}
                            className={`flex min-w-0 flex-1 items-center gap-1 ${
                              idx > 0 ? 'border-l viewport-border pl-2' : ''
                            }`}
                            data-testid={`phase-channel-${phase}`}
                          >
                            <HintTooltip
                              content={`${phaseTitle} (${intl.formatNumber(phaseCount)}) · ${intl.formatMessage(messages.toggleVisibility)}`}
                              side="top"
                            >
                              <button
                                type="button"
                                onClick={() => {
                                  if (phase === 'solid' && hasMixedSolid) {
                                    const nextVisible = !channelVisible;
                                    updatePhase('solid', { visible: nextVisible });
                                    updateRigid({ visible: nextVisible });
                                  } else {
                                    updatePhase(phase, { visible: !ctrl.visible });
                                  }
                                }}
                                aria-pressed={channelVisible}
                                aria-label={`${phaseTitle}: ${intl.formatMessage(messages.toggleVisibility)}`}
                                className={`inline-flex h-[22px] shrink-0 items-center gap-1 rounded-full border px-2 font-semibold transition-opacity ${
                                  channelVisible
                                    ? 'viewport-border bg-[var(--viewport-hover)]'
                                    : 'border-transparent opacity-45 hover:opacity-80'
                                }`}
                              >
                                {channelVisible ? (
                                  <Eye className="h-3 w-3 shrink-0" />
                                ) : (
                                  <EyeOff className="h-3 w-3 shrink-0" />
                                )}
                                <PhaseGlyph phase={phase} hex={pal.uniformHex} />
                                <span className="whitespace-nowrap">{phaseTitle}</span>
                              </button>
                            </HintTooltip>

                            <div className="min-w-0 flex-1">
                              <ResultFieldSelect
                                key={`${modelKey}:${meta.sourcePhase}`}
                                phase={meta.sourcePhase}
                                size="xs"
                                tone="viewport"
                                aria-label={`${phaseTitle} ${intl.formatMessage(messages.phaseFieldSelect)}`}
                                title={fieldSelectLabel}
                                value={meta.effectiveUniformColor ? '__uniform__' : (activeGroup?.id ?? '')}
                                disabled={!ctrl.visible}
                                onValueChange={(val) => {
                                  if (val === '__uniform__') {
                                    updatePhase(phase, { uniformColor: true });
                                  } else {
                                    const nextGroup = groups.find((g) => g.id === val);
                                    if (nextGroup) {
                                      updatePhase(phase, {
                                        uniformColor: false,
                                        fieldKey: nextGroup.primary.key,
                                        customRange: null,
                                      });
                                    }
                                  }
                                }}
                                className="h-[22px] rounded-full px-2 text-xs"
                                options={[
                                  ...groups.map((g) => ({ value: g.id, label: g.label, fieldKey: g.primary.key })),
                                  { value: '__uniform__', label: intl.formatMessage(messages.uniform) },
                                ]}
                              />
                            </div>

                            {activeGroup && !meta.effectiveUniformColor && activeGroup.components.length > 1 && (
                              <div className="w-[76px] min-w-0 shrink">
                                <AppSelect
                                  size="xs"
                                  tone="viewport"
                                  aria-label={`${phaseTitle} ${intl.formatMessage(messages.phaseComponentSelect)}`}
                                  title={compSelectLabel}
                                  value={meta.resolvedFieldKey}
                                  disabled={!ctrl.visible}
                                  onValueChange={(val) => {
                                    updatePhase(phase, {
                                      fieldKey: val,
                                      customRange: null,
                                    });
                                  }}
                                  className="h-[22px] rounded-full px-2 text-xs"
                                  options={activeGroup.components.map((comp) => ({
                                    value: comp.field.key,
                                    label: componentDisplayLabel(comp.suffix, intl),
                                  }))}
                                />
                              </div>
                            )}

                            <HintTooltip
                              content={`${phaseTitle} ${intl.formatMessage(messages.scaleSettings)}`}
                              side="top"
                            >
                              <button
                                type="button"
                                data-scale-trigger="true"
                                onClick={() =>
                                  setPopoverPhase((current) => (current === phase ? null : phase))
                                }
                                aria-expanded={popoverPhase === phase}
                                aria-label={`${phaseTitle} ${intl.formatMessage(messages.scaleSettings)}`}
                                className={`inline-flex h-[22px] w-[22px] shrink-0 items-center justify-center rounded-full border transition-colors ${
                                  popoverPhase === phase
                                    ? 'border-[var(--viewport-accent,#2563eb)] bg-[var(--viewport-hover)]'
                                    : 'viewport-border hover:bg-[var(--viewport-hover)]'
                                }`}
                              >
                                <SlidersHorizontal className="h-3 w-3 opacity-80" aria-hidden="true" />
                              </button>
                            </HintTooltip>
                          </div>
                        );
                      })}
                    </div>

                    {series.frames.length > 1 && (
                      <ResultPlayback
                        embedded
                        count={series.frames.length}
                        index={index}
                        ready={playbackReady}
                        frames={series.frames}
                        timeUnit={frame?.time_unit ?? 's'}
                        onChange={advance}
                        onSeek={seek}
                        onPreparePlayback={preparePlayback}
                        onExport={exportSeriesVideo}
                        onCancelExport={() => exportCancelRef.current?.()}
                        exporting={exporting}
                        timeText={timeText}
                        playToggleSignal={playToggleSignal}
                        exportOptions={exportOptions}
                        onExportOptionsChange={setExportOptions}
                        exportProgress={exportProgress}
                      />
                    )}
                  </div>
                </>
              ) : (
                <>
                  {field && appearance === 'field' && frame && (
                    <div className="pointer-events-none absolute bottom-[88px] right-4 z-[4] w-[224px]">
                      <FieldLegend
                        frame={frame}
                        field={field}
                        label={fieldLabel}
                        unit={fields.find((item) => item.key === field)?.unit}
                        background={background}
                      />
                    </div>
                  )}
                  {(series.frames.length > 1 || (fields.length > 0 && appearance === 'field')) && (
                    <div className="no-drag viewport-panel viewport-text viewport-border pointer-events-auto absolute inset-x-3 bottom-3 z-[8] flex flex-col overflow-visible rounded-2xl border shadow-lg backdrop-blur-lg">
                      {fields.length > 0 && appearance === 'field' && (
                        <label className="flex min-w-0 items-center gap-2 border-b viewport-border px-2.5 py-1.5 text-xs">
                          <span className="viewport-muted shrink-0">
                            {intl.formatMessage(messages.field)}
                          </span>
                          <div className="min-w-0 flex-1">
                            <ResultFieldSelect
                              key={modelKey} phase={standalonePhase}
                              size="xs"
                              tone="viewport"
                              aria-label={intl.formatMessage(messages.field)}
                              className="h-[22px] rounded-full px-2 text-xs"
                              value={field}
                              onValueChange={(value) => setRequestedField(value)}
                              options={[
                                { value: '', label: intl.formatMessage(messages.uniform) },
                                ...fields.map(({ key, label }) => ({
                                  fieldKey: label ?? key,
                                  value: key,
                                  label: label ?? key,
                                })),
                              ]}
                            />
                          </div>
                        </label>
                      )}
                      {series.frames.length > 1 && (
                        <ResultPlayback
                          embedded
                          count={series.frames.length}
                          index={index}
                          ready={playbackReady}
                          frames={series.frames}
                          timeUnit={frame?.time_unit ?? 's'}
                          onChange={advance}
                          onSeek={seek}
                          onPreparePlayback={preparePlayback}
                          onExport={exportSeriesVideo}
                          onCancelExport={() => exportCancelRef.current?.()}
                          exporting={exporting}
                          timeText={timeText}
                          playToggleSignal={playToggleSignal}
                          exportOptions={exportOptions}
                          onExportOptionsChange={setExportOptions}
                          exportProgress={exportProgress}
                        />
                      )}
                    </div>
                  )}
                </>
              )}
            </ParticlePreview>
          </div>
        </section>
      )}
    </div>
  );
}

